from __future__ import annotations

import threading
from datetime import date
from types import SimpleNamespace

from app.services import model_runner as mr
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, ModelMetrics, QuantModel


def _model(mid="m_dbl", initial_capital=1_000_000.0):
    g = Genome(strategy_id="example_boll_breakout", params={},
               max_positions=5, max_exposure_pct=0.8)
    return QuantModel(id=mid, name=mid, source="test", genome=g,
                      metrics=ModelMetrics(), listed=True,
                      initial_capital=initial_capital)


class _Eng:
    """固定返回单一买入信号的策略引擎桩。"""
    def run(self, sid, target, params=None):
        return SimpleNamespace(rows=[{"symbol": "600519", "close": 10.0,
                                      "name": "贵州茅台", "score": 88}])

    def get(self, sid):
        return SimpleNamespace(meta={"name": sid})


class _FlakyEng:
    """首次 run 抛异常(模拟数据未就绪), 之后恢复。"""
    def __init__(self):
        self.calls = 0

    def run(self, sid, target, params=None):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("数据未就绪")
        return SimpleNamespace(rows=[{"symbol": "600519", "close": 10.0, "name": "茅台", "score": 88}])

    def get(self, sid):
        return SimpleNamespace(meta={"name": sid})


def test_strategy_failure_not_marked_already_ran(tmp_path):
    """评审R6 #4: 策略临时失败不标记 already_ran, 恢复后同日可重试并成交。"""
    model = _model("m_flaky")
    prices = {"600519": 10.0}
    eng = _FlakyEng()
    r1 = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                            last_prices=prices, as_of=date(2026, 7, 15))
    assert r1.get("strategy_ok") is False
    assert not mr.already_ran(str(tmp_path), "m_flaky", "2026-07-15"), "失败不该标记已运行"

    r2 = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                            last_prices=prices, as_of=date(2026, 7, 15))
    assert r2.get("skipped") != "already_ran"
    assert any(a["side"] == "BUY" for a in r2["actions"]), "恢复后应产生买入"
    assert mr.already_ran(str(tmp_path), "m_flaky", "2026-07-15"), "成功后才标记"


def test_concurrent_daily_run_no_double_buy(tmp_path):
    model = _model()
    prices = {"600519": 10.0}
    eng = _Eng()
    barrier = threading.Barrier(8)

    def _run():
        barrier.wait()
        mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                           last_prices=prices, as_of=date(2026, 7, 15))

    ts = [threading.Thread(target=_run) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_m_dbl")
    buys = [t for t in acc.state["trades"] if t["side"] == "BUY" and t["code"] == "600519"]
    assert len(buys) == 1, f"并发应只成交1笔, 实际{len(buys)}笔(重复买入未修)"
    pos = acc.state["positions"].get("600519")
    assert pos and pos["qty"] == buys[0]["qty"], "持仓量应等于唯一那笔买单, 无叠加"


def test_second_run_same_day_is_noop(tmp_path):
    model = _model("m_seq")
    prices = {"600519": 10.0}
    eng = _Eng()
    r1 = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                            last_prices=prices, as_of=date(2026, 7, 15))
    assert r1.get("skipped") != "already_ran"
    assert any(a["side"] == "BUY" for a in r1["actions"])
    r2 = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                            last_prices=prices, as_of=date(2026, 7, 15))
    assert r2.get("skipped") == "already_ran", "同交易日第二次应 no-op"
    assert r2["actions"] == []
    assert mr.already_ran(str(tmp_path), "m_seq", "2026-07-15")


def test_new_trade_date_runs_again(tmp_path):
    model = _model("m_day2")
    prices = {"600519": 10.0}
    eng = _Eng()
    mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                       last_prices=prices, as_of=date(2026, 7, 15))
    r2 = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                            last_prices=prices, as_of=date(2026, 7, 16))
    assert r2.get("skipped") != "already_ran", "新交易日应再次运作"


def test_backfill_does_not_reset_today_marker(tmp_path):
    """自查修复回归: 跑今天→回填昨天→再触发今天, 今天必须仍被幂等拦住。
    (旧实现标记是单日期, 回填会覆盖'今天'标记 → 重复买入。)"""
    model = _model("m_backfill")
    prices = {"600519": 10.0}
    eng = _Eng()
    r_today = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                                 last_prices=prices, as_of=date(2026, 7, 16))
    assert r_today.get("skipped") != "already_ran"

    r_back = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                                last_prices=prices, as_of=date(2026, 7, 15))
    assert r_back.get("skipped") != "already_ran", "回填昨天应允许"

    r_again = mr.run_model_daily(model, data_dir=str(tmp_path), strategy_engine=eng,
                                 last_prices=prices, as_of=date(2026, 7, 16))
    assert r_again.get("skipped") == "already_ran", "回填后今天标记不能丢"

    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_m_backfill")
    buys_today = [t for t in acc.state["trades"]
                  if t["side"] == "BUY" and t["date"] == "2026-07-16"]
    assert len(buys_today) == 1, f"今天应只有1笔买入, 实际{len(buys_today)}笔"


def test_already_ran_catches_marker_lost_in_file_but_present_in_shadow_db(tmp_path):

    from app.services import control_store as cs

    cs.shadow_run_marker(str(tmp_path), "m_race", "2026-09-06")

    assert not (tmp_path / "model_runs.json").exists()
    assert mr.already_ran(str(tmp_path), "m_race", "2026-09-06") is True, \
        "文件丢了标记, 影子库还在, 必须靠影子库兜住, 否则会重复运行重复买入"
    assert mr.already_ran(str(tmp_path), "m_race", "2026-09-05") is False, \
        "影子库里没有的日期不能被误判成已运行"


def test_mutation_file_only_check_would_miss_shadow_marker(tmp_path):
    """变异: 把 `already_ran` 打回本轮修复前的实现(只查文件, 不查影子库) →
    上面那条场景必须重新变成漏判(误判"没跑过"), 证明用例测到了这次修复的点子上。
    """
    from app.services import control_store as cs

    cs.shadow_run_marker(str(tmp_path), "m_race2", "2026-09-06")

    def _pre_fix_already_ran(data_dir, model_id, trade_date):
        markers = mr._load_run_markers(data_dir)
        if markers is None:
            return True
        return trade_date in mr._marker_dates(markers, model_id)

    orig = mr.already_ran
    try:
        mr.already_ran = _pre_fix_already_ran
        assert mr.already_ran(str(tmp_path), "m_race2", "2026-09-06") is False, \
            "还原的修复前实现必须复现漏判, 否则本用例没测到点子上"
    finally:
        mr.already_ran = orig

    assert mr.already_ran(str(tmp_path), "m_race2", "2026-09-06") is True, \
        "修复后的真实实现必须靠影子库兜住"


def test_corrupted_marker_file_blocks_trading_until_manual_recovery(tmp_path):

    p = tmp_path / "model_runs.json"
    p.write_text("{not json", encoding="utf-8")
    assert mr.already_ran(str(tmp_path), "m_x", "2026-09-07") is True, "首次损坏应fail-closed"
    assert mr.already_ran(str(tmp_path), "m_x", "2026-09-07") is True, \
        "损坏状态应持续, 不能只挡第一次检查"
    assert mr.already_ran(str(tmp_path), "m_y", "2026-09-07") is True, \
        "损坏期间应阻塞所有模型, 不止最初查询的那一个"

    (tmp_path / "model_runs.json.corrupt").unlink()
    assert mr.already_ran(str(tmp_path), "m_z", "2026-09-07") is False, \
        "人工确认恢复后应能正常判断(新模型此前未运行过)"


def test_mutation_marker_missing_after_move_would_be_treated_as_never_run(tmp_path):
    """变异: 把 `_load_run_markers` 打回本轮修复前的实现(挪走文件即视为"损坏态消失",
    不持久记录损坏标记) → 第二次检查必须重新变成误判"未运行", 证明上面的用例
    测到了这次修复的点子上。"""
    import json as _json

    p = tmp_path / "model_runs.json"
    p.write_text("{not json", encoding="utf-8")

    def _pre_fix_load_run_markers(data_dir):
        try:
            from app.services.control_store import read_run_markers
            db = read_run_markers(data_dir)
            if db is not None:
                return db
        except Exception:
            pass
        pp = mr._run_marker_path(data_dir)
        if not pp.exists():
            return {}
        try:
            return _json.loads(pp.read_text(encoding="utf-8"))
        except Exception:
            try:
                pp.replace(pp.with_suffix(".json.corrupt"))
            except Exception:
                pass
            return None

    orig = mr._load_run_markers
    try:
        mr._load_run_markers = _pre_fix_load_run_markers
        assert mr.already_ran(str(tmp_path), "m_x", "2026-09-07") is True
        assert mr.already_ran(str(tmp_path), "m_x", "2026-09-07") is False, \
            "还原的修复前实现必须复现'只挡一次'的漏判, 否则本用例没测到点子上"
    finally:
        mr._load_run_markers = orig


    p.write_text("{not json", encoding="utf-8")
    assert mr.already_ran(str(tmp_path), "m_x2", "2026-09-07") is True
    assert mr.already_ran(str(tmp_path), "m_x2", "2026-09-07") is True, "修复后应持续fail-closed"


def test_marker_backward_compat_old_string_format(tmp_path):
    """旧格式(单字符串)标记文件仍被识别为已运作。"""
    import json as _json
    (tmp_path / "model_runs.json").write_text(
        _json.dumps({"m_old": "2026-07-16"}), encoding="utf-8")
    assert mr.already_ran(str(tmp_path), "m_old", "2026-07-16") is True
    assert mr.already_ran(str(tmp_path), "m_old", "2026-07-15") is False
