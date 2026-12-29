from __future__ import annotations

import types
from datetime import date, datetime

import duckdb
import pytest

from app.services import daily_sync_guard as g

FULL, PART = 5217, 1718


def _repo(tmp_path, counts: dict[str, int], boom: bool = False):
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR)")
    for d, n in counts.items():
        conn.executemany(
            "INSERT INTO kline_daily VALUES (?, ?)", [(d, f"{i:06d}") for i in range(n)]
        )

    def run(sql, params=None):
        if boom:
            raise RuntimeError("库不可用")
        return conn.execute(sql, params or []).fetchall()

    latest = max(counts) if counts else None
    return types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path),
        execute_all=run,
        latest_daily_date=lambda: date.fromisoformat(latest) if latest else None,
    )


PROD_SHAPE = {"2026-10-16": FULL, "2026-10-19": FULL, "2026-10-20": PART, "2026-10-21": 1735}


def test_day_ready_flags_partial_today_and_passes_full(tmp_path):
    ok, rows, ref = g.day_ready(_repo(tmp_path, PROD_SHAPE), date(2026, 10, 21))
    assert (ok, rows, ref) == (False, 1735, FULL)
    assert (
        g.day_ready(_repo(tmp_path, {**PROD_SHAPE, "2026-10-21": FULL}), date(2026, 10, 21))[0]
        is True
    )
    assert g.day_ready(_repo(tmp_path, {"2026-10-20": FULL}), date(2026, 10, 21))[0] is False, (
        "当天一行都没有也算没准备好"
    )
    assert g.day_ready(_repo(tmp_path, {"2026-10-21": 80}), date(2026, 10, 21))[0] is True, (
        "没有历史参照(首次拉取)不拦"
    )


def test_ensure_day_ready_raises_with_numbers(tmp_path):
    with pytest.raises(g.DailyNotReady, match=r"1735.*5217"):
        g.ensure_day_ready(_repo(tmp_path, PROD_SHAPE), date(2026, 10, 21))


def test_heal_start_goes_back_to_latest_complete_day(tmp_path):

    assert g.heal_start(_repo(tmp_path, PROD_SHAPE), date(2026, 10, 21)) == date(2026, 10, 19)
    healthy = {**PROD_SHAPE, "2026-10-20": FULL, "2026-10-21": FULL}
    assert g.heal_start(_repo(tmp_path, healthy), date(2026, 10, 21)) == date(2026, 10, 21)
    assert g.heal_start(_repo(tmp_path, PROD_SHAPE, boom=True), date(2026, 10, 21)) == date(
        2026, 10, 21
    ), "读不到时退回旧行为, 不让同步整个失败"


class _Sched:
    def __init__(self):
        self.jobs = []

    def add_job(self, fn, **kw):
        self.jobs.append((fn, kw))


def test_schedule_retry_is_bounded(tmp_path):
    s, tries = _Sched(), {}
    now = datetime(2026, 10, 21, 17, 0).astimezone()
    got = [
        g.schedule_retry(s, lambda: None, "j", tries, "d", max_tries=2, delay_min=10, now=now)
        for _ in range(3)
    ]
    assert got == [True, True, False] and len(s.jobs) == 2, "超过上限必须停, 不能无限重试"
    assert s.jobs[0][1]["id"] == "j" and s.jobs[0][1]["replace_existing"] is True


def test_ready_or_retry(tmp_path):
    s = _Sched()
    partial = _repo(tmp_path, PROD_SHAPE)
    args = dict(max_tries=3, delay_min=10)
    assert (
        g.ready_or_retry(s, partial, lambda: None, "j", {}, today=date(2026, 10, 21), **args)
        is False
    )
    assert len(s.jobs) == 1, "交易日且不完整: 必须登记重试"
    full = _repo(tmp_path, {**PROD_SHAPE, "2026-10-21": FULL})
    assert (
        g.ready_or_retry(s, full, lambda: None, "j", {}, today=date(2026, 10, 21), **args) is True
    )
    assert (
        g.ready_or_retry(s, partial, lambda: None, "j", {}, today=date(2026, 10, 24), **args)
        is True
    ), "周六不是交易日, 没有当天日K也不拦"
    assert len(s.jobs) == 1


class _Stop(Exception):
    pass


def _pipeline_env(tmp_path, monkeypatch, counts):
    from app.jobs import daily_pipeline as dp

    repo = _repo(tmp_path, counts)
    cap = types.SimpleNamespace(has=lambda c: True)
    seen: dict = {}
    monkeypatch.setattr(dp.instrument_sync, "sync_instruments", lambda d: 0)
    monkeypatch.setattr(dp, "_resolve_universe", lambda c, r: ["000001.SZ"])
    monkeypatch.setattr(dp, "_invalidate", lambda *_a, **_k: None)
    monkeypatch.setattr(dp._prefs, "get_pipeline_pull_a_share", lambda: True)
    monkeypatch.setattr(dp, "legacy_quote_channel_available", lambda: False)
    monkeypatch.setattr("app.services.trade_calendar.is_trading_day", lambda *a, **k: True)

    class _D(date):
        @classmethod
        def today(cls):
            return date(2026, 10, 21)

    monkeypatch.setattr("datetime.date", _D)

    def fake_sync(universe, repo_, capset, start_date=None, end_date=None, **kw):
        seen["start"] = start_date.date()
        return 0

    monkeypatch.setattr(dp.kline_sync, "sync_and_persist_daily_batch", fake_sync)

    def stop(*_a, **_k):
        raise _Stop()

    monkeypatch.setattr(dp, "_refresh_instruments_view", lambda *a, **k: None)
    return dp, repo, cap, seen, stop


def test_pipeline_start_heals_partial_day_and_fails_when_today_incomplete(tmp_path, monkeypatch):
    dp, repo, cap, seen, _ = _pipeline_env(tmp_path, monkeypatch, PROD_SHAPE)
    msgs = []
    with pytest.raises(g.DailyNotReady):
        dp._run_now_locked(repo, cap, lambda stage, pct, msg, **kw: msgs.append((stage, msg)))
    assert seen["start"] == date(2026, 10, 19), "起点必须取最新完整日, 不是 latest_daily(10-21)"
    assert any("未发布完整" in m for _s, m in msgs), "必须给出可读的失败原因"


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    from app.config import settings as app_settings

    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    return tmp_path


def test_pipeline_schedule_never_earlier_than_settle_time(prefs):
    from app.services import preferences as p

    assert p.get_pipeline_schedule() == {"hour": 16, "minute": 45}, "没配置时的默认值"
    p.save({"pipeline_schedule": {"hour": 15, "minute": 30}})
    assert p.get_pipeline_schedule() == {"hour": 16, "minute": 45}, (
        "存量 15:30 也要抬到下限, 显示与实际一致"
    )
    assert p.set_pipeline_schedule(15, 0) == {"hour": 16, "minute": 45}
    assert p.set_pipeline_schedule(18, 5) == {"hour": 18, "minute": 5}, "晚于下限的设置原样保留"
    assert p.get_pipeline_schedule() == {"hour": 18, "minute": 5}


def test_scheduler_registers_new_times_and_ready_gated_jobs(prefs, tmp_path):

    import asyncio

    from app.jobs import daily_pipeline as dp

    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))

    async def _run():
        sch = dp.start_scheduler(repo, types.SimpleNamespace(has=lambda c: True))
        try:

            def hm(job_id):
                f = {x.name: str(x) for x in sch.get_job(job_id).trigger.fields}
                return int(f["hour"]), int(f["minute"])

            assert sch.get_job("memory_trim") is not None, "定期内存回收必须注册进调度器"
            return hm("daily_pipeline"), hm("equity_snapshot"), hm("qt_run_listed_models")
        finally:
            sch.shutdown(wait=False)

    assert asyncio.run(_run()) == ((16, 45), (17, 20), (17, 25))
