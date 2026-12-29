from __future__ import annotations

import asyncio
import types
from datetime import date, timedelta

import duckdb
import pytest

from app.services import daily_sync_guard as g
from app.services import model_runner as mr
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

MID = "m_p4"
CODE = "600519"


class _BuyEng:
    def run(self, sid, target, params=None):
        return types.SimpleNamespace(rows=[{"symbol": CODE, "close": 10.0, "name": "茅台", "score": 88}])

    def get(self, sid):
        return types.SimpleNamespace(meta={"name": sid})


class _NoSignalEng:
    def run(self, sid, target, params=None):
        return types.SimpleNamespace(rows=[])

    def get(self, sid):
        return types.SimpleNamespace(meta={"name": sid})


class _Repo:
    """kline_daily 夹具: 当天行数满额(过 day_ready); price_boom/all_boom 控制取价/全部查询失败。"""

    def __init__(self, data_dir, today: date, *, closes=None, price_boom=False, all_boom=False,
                 today_rows=100):
        self.store = types.SimpleNamespace(data_dir=str(data_dir))
        self.price_boom, self.all_boom = price_boom, all_boom
        self.conn = duckdb.connect(":memory:")
        self.conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR, close DOUBLE)")
        prev = (today - timedelta(days=1)).isoformat()
        for d, n in ((prev, 100), (today.isoformat(), today_rows)):
            self.conn.executemany("INSERT INTO kline_daily VALUES (?, ?, ?)",
                                  [(d, f"{900000 + i:06d}", 1.0) for i in range(n)])
        for code, px in (closes or {}).items():
            self.conn.execute("INSERT INTO kline_daily VALUES (?, ?, ?)", [today.isoformat(), code, px])

    def execute_all(self, sql, params=None):
        if self.all_boom or (self.price_boom and "ROW_NUMBER" in sql):
            raise RuntimeError("IO Error: database is locked")
        return self.conn.execute(sql, params or []).fetchall()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr("app.services.trade_calendar.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("app.services.quant_models.is_model_trading", lambda m: True)
    alarms: list[tuple[str, str, str]] = []
    from app.services import ops_notify
    monkeypatch.setattr(ops_notify, "alarm",
                        lambda kind, title, detail, **kw: alarms.append((kind, title, str(detail))) or "sent")
    calls = {"run_model_daily": 0}
    real = mr.run_model_daily

    def _spy(*a, **k):
        calls["run_model_daily"] += 1
        return real(*a, **k)

    monkeypatch.setattr(mr, "run_model_daily", _spy)
    return types.SimpleNamespace(dd=str(tmp_path), alarms=alarms, calls=calls)


def _seed_position(dd: str, buy_day: date) -> QuantModel:
    m = QuantModel(id=MID, name=MID, source="test", metrics=ModelMetrics(), listed=True,
                   initial_capital=1_000_000.0,
                   genome=Genome(strategy_id="example_boll_breakout", params={}, holding_days=1,
                                 max_positions=5, max_exposure_pct=0.8))
    ModelStore(dd).save(m)
    mr.run_model_daily(m, data_dir=dd, strategy_engine=_BuyEng(), last_prices={CODE: 10.0}, as_of=buy_day)
    assert _held(dd), "夹具没建出持仓"
    return m


def _held(dd: str) -> int:
    acc = PaperAccount(dd, initial_cash=1_000_000.0, account_id=f"model_{MID}")
    return int((acc.state.get("positions", {}).get(CODE) or {}).get("qty", 0))


BUY, RUN = date(2026, 7, 15), date(2026, 7, 16)


def test_strict_price_failure_aborts_before_any_model_runs(env):
    from app.services.price_lookup import last_close_prices_strict
    _seed_position(env.dd, BUY)
    env.calls["run_model_daily"] = 0
    repo = _Repo(env.dd, RUN, price_boom=True)
    res = mr.run_all_listed(data_dir=env.dd, store=ModelStore(env.dd), strategy_engine=_NoSignalEng(),
                            last_prices_fn=lambda codes: last_close_prices_strict(repo, codes), as_of=RUN)
    assert set(res) == {"ran", "results", "aborted"} and res["ran"] == 0 and res["results"] == [], res
    assert res["aborted"].startswith("取价失败") and "database is locked" in res["aborted"]
    assert env.calls["run_model_daily"] == 0, "中止时一个模型都不许运行"
    assert not mr.already_ran(env.dd, MID, RUN.isoformat()), "中止不许写'今天已运行'标记(否则重试什么都不做)"
    assert _held(env.dd) > 0
    assert ("model_run", "取价失败, 模型运行已中止") in [a[:2] for a in env.alarms], env.alarms


def test_missing_price_is_listed_not_aborted(env, caplog):
    import logging

    from app.services.price_lookup import last_close_prices_strict
    _seed_position(env.dd, BUY)
    repo = _Repo(env.dd, RUN)
    with caplog.at_level(logging.WARNING):
        res = mr.run_all_listed(data_dir=env.dd, store=ModelStore(env.dd), strategy_engine=_NoSignalEng(),
                                last_prices_fn=lambda codes: last_close_prices_strict(repo, codes),
                                as_of=RUN)
    assert res["ran"] == 1 and "aborted" not in res
    assert res["missing_price"] == [CODE], res
    assert CODE in caplog.text and "查不到日K收盘价" in caplog.text, "缺价不许再静默"
    assert _held(env.dd) > 0 and env.alarms == []


def test_normal_day_result_shape_unchanged_and_sells(env):
    """回归: 有价的正常日返回体只有 ran/results 两个字段(与改前一致), 到期持仓照常卖出。"""
    from app.services.price_lookup import last_close_prices_strict
    _seed_position(env.dd, BUY)
    repo = _Repo(env.dd, RUN, closes={CODE: 11.0})
    res = mr.run_all_listed(data_dir=env.dd, store=ModelStore(env.dd), strategy_engine=_NoSignalEng(),
                            last_prices_fn=lambda codes: last_close_prices_strict(repo, codes), as_of=RUN)
    assert set(res) == {"ran", "results"} and res["ran"] == 1, res
    assert [a["side"] for a in res["results"][0]["actions"]] == ["SELL"]
    assert _held(env.dd) == 0 and env.alarms == []


def test_lenient_lookup_keeps_empty_contract_but_warns(caplog):
    import logging

    from app.services.price_lookup import (
        PriceLookupError,
        last_close_prices,
        last_close_prices_strict,
    )
    repo = types.SimpleNamespace(execute_all=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("坏库")))
    with caplog.at_level(logging.WARNING):
        assert last_close_prices(repo, [CODE]) == {}
    assert "last_close_prices 查询失败" in caplog.text, "宽松版失败至少要留 WARNING"
    with pytest.raises(PriceLookupError, match="最新收盘价查询失败"):
        last_close_prices_strict(repo, [CODE])


def _pipeline_job(env, monkeypatch, repo, fn):

    from app.jobs import daily_pipeline as dp
    monkeypatch.setattr(dp, "_get_app_state",
                        lambda: types.SimpleNamespace(strategy_engine=_NoSignalEng(), depth_service=None))
    results: list[dict] = []
    real_run_all = mr.run_all_listed

    def _capture(**kw):
        results.append(real_run_all(**kw))
        return results[-1]

    monkeypatch.setattr(mr, "run_all_listed", _capture)

    async def _run():
        sch = dp.start_scheduler(repo, types.SimpleNamespace(has=lambda c: True))
        try:
            return fn(sch.get_job("qt_run_listed_models").func, sch)
        finally:
            sch.shutdown(wait=False)

    return asyncio.run(_run()), results


def test_pipeline_price_failure_aborts_and_schedules_independent_retry(env, monkeypatch):
    today = date.today()
    _seed_position(env.dd, today - timedelta(days=7))
    repo = _Repo(env.dd, today, price_boom=True, closes={CODE: 11.0})

    def body(job, sch):
        job()
        return (sch.get_job("qt_run_listed_models_price_retry") is not None,
                sch.get_job("qt_run_listed_models_retry") is not None)

    (price_retry, ready_retry), results = _pipeline_job(env, monkeypatch, repo, body)
    assert results and results[0].get("aborted"), f"取价失败仍被当成正常运行: {results}"
    assert _held(env.dd) > 0
    assert not mr.already_ran(env.dd, MID, today.isoformat()), "取价失败那轮被记成'已运行'"
    assert ("model_run", "取价失败, 模型运行已中止") in [a[:2] for a in env.alarms], env.alarms
    assert price_retry is True, "取价中止后必须登记独立的重试作业"
    assert ready_retry is False, "不许占用'日K未就绪'的重试作业"


def test_pipeline_price_retry_exhaustion_alarms_not_sold_and_counter_is_separate(env, monkeypatch):
    today = date.today()
    _seed_position(env.dd, today - timedelta(days=7))
    repo = _Repo(env.dd, today, price_boom=True)

    def body(job, sch):
        for _ in range(13):
            job()

        repo.price_boom = False
        repo.conn.execute("DELETE FROM kline_daily WHERE date = ?", [today.isoformat()])
        sch.remove_all_jobs()
        job()
        return sch.get_job("qt_run_listed_models_retry") is not None

    ready_retry, results = _pipeline_job(env, monkeypatch, repo, body)
    assert len(results) == 13 and all(r.get("aborted") for r in results)
    give_up = [a for a in env.alarms if a[1] == "今日未卖出/未运行上架模型"]
    assert len(give_up) == 1 and "已重试 12 次" in give_up[0][2], env.alarms
    assert ready_retry is True, "取价重试用光后, 日K未就绪的重试也跟着没了 —— 两个计数串了"


def test_pipeline_day_ready_exception_alarms_and_retries(env, monkeypatch):
    today = date.today()
    repo = _Repo(env.dd, today, all_boom=True)

    def body(job, sch):
        job()
        return sch.get_job("qt_run_listed_models_retry") is not None

    ready_retry, results = _pipeline_job(env, monkeypatch, repo, body)
    assert results == [], "就绪检查都失败了, 不许运行模型"
    assert ready_retry is True
    assert any(a[0] == "day_not_ready" and "日K就绪检查失败" in a[1] for a in env.alarms), env.alarms


def test_ready_or_retry_treats_exception_as_not_ready(env):
    class _Sched:
        def __init__(self):
            self.jobs = []

        def add_job(self, fn, **kw):
            self.jobs.append(kw["id"])

    s = _Sched()
    repo = _Repo(env.dd, date(2026, 10, 21), all_boom=True)
    assert g.ready_or_retry(s, repo, lambda: None, "j", {}, max_tries=2, delay_min=1,
                            today=date(2026, 10, 21)) is False
    assert s.jobs == ["j"]
    assert any(a[0] == "day_not_ready" for a in env.alarms)


def test_manual_entries_return_aborted_not_silent(env):
    from app.api import models as models_api
    from app.api.remote.tasks import run_ as remote_run

    _seed_position(env.dd, BUY)
    env.calls["run_model_daily"] = 0
    repo = _Repo(env.dd, RUN, price_boom=True, closes={CODE: 11.0})
    state = types.SimpleNamespace(repo=repo, strategy_engine=_NoSignalEng(), depth_service=None)
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=state))

    r1 = models_api.run_daily(request)
    assert r1.get("aborted") and r1["ran"] == 0, f"手动 /models/run_daily 仍静默: {r1}"
    c = types.SimpleNamespace(request=request, dd=env.dd, store=ModelStore(env.dd), eng=state.strategy_engine,
                              task="run_daily", body={}, q=lambda n, d=None: d)
    r2 = remote_run.run_daily(c)
    assert r2.get("aborted") and r2["ran"] == 0 and r2["task"] == "run_daily", f"remote run_daily 仍静默: {r2}"
    assert env.calls["run_model_daily"] == 0 and _held(env.dd) > 0
