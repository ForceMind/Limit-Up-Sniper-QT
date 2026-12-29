from __future__ import annotations

import pytest

from app.services import trade_forensics
from app.services.model_runtime import RuntimeLedger
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, ModelMetrics, QuantModel


class _FakeDepth:
    def __init__(self, snap=None, boom=False):
        self._snap = snap or {"ts": "2026-09-08T11:10:00", "source": "single",
                              "ask_vols": [0.0, 0, 0, 0, 0],
                              "bid_vols": [52000.0, 3100, 900, 400, 120],
                              "sealed_up": True, "sealed_down": False}
        self._boom = boom

    def snapshot_for_audit(self, symbol):
        if self._boom:
            raise RuntimeError("盘口服务挂了")
        return self._snap


def _ledger(tmp_path, monkeypatch, *, depth=None, prev_close=10.0, mid="m_f"):
    if prev_close:
        monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                            lambda dd, codes, before: ({c: prev_close for c in codes}, ""))
    else:
        monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                            lambda dd, codes, before: ({}, "duckdb 挂了"))
    m = QuantModel(id=mid, name="取证用例", source="test",
                   genome=Genome(strategy_id="s", params={}, holding_days=5,
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
                   initial_capital=100_000.0)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=f"model_{mid}")
    return RuntimeLedger(str(tmp_path), m, acc, depth_service=depth), acc


def test_buy_and_sell_both_leave_forensics(tmp_path, monkeypatch):
    led, acc = _ledger(tmp_path, monkeypatch, depth=_FakeDepth())
    assert led.buy("600000", 10.30, 100, as_of="2026-09-08")["status"] == "ok"
    acc.mark_available("600000")
    assert led.sell("600000", 10.50, 100, as_of="2026-09-08")["status"] == "ok"

    recs = trade_forensics.read_recent(str(tmp_path))
    assert len(recs) == 2, f"买卖两侧都该留取证, 实际 {len(recs)} 条"
    sides = {r["side"] for r in recs}
    assert sides == {"BUY", "SELL"}
    for r in recs:
        assert r["action_id"], "缺 action_id 就无法与账本成交/outbox 对齐"
        assert r["gate"]["prev_close"] == 10.0
        assert r["gate"]["prev_close_source"] == "daily"
        assert r["gate"]["limit_line"] == 0.095
        assert r["depth"]["source"] == "single"
        assert r["depth"]["bid_vols"][0] == 52000.0


def test_gate_records_verdict_and_source_when_prev_close_falls_back(tmp_path, monkeypatch):
    """日线源失败、靠分钟K第二源成交时, 来源必须如实记成 minute_hint。"""
    led, _ = _ledger(tmp_path, monkeypatch, depth=_FakeDepth(), prev_close=None, mid="m_hint")
    res = led.buy("600000", 10.30, 100, as_of="2026-09-08", prev_close_hint=10.0)
    assert res["status"] == "ok", res
    r = trade_forensics.read_recent(str(tmp_path))[0]
    assert r["gate"]["prev_close_source"] == "minute_hint"
    assert r["gate"]["verdict"] == "allow"
    assert r["gate"]["chg"] == pytest.approx(0.03)


def test_depth_unavailable_is_recorded_not_dropped(tmp_path, monkeypatch):
    """盘口取不到时**仍要落一条**并写明原因 —— "取不到"与"封死"是不同结论。"""
    led, _ = _ledger(tmp_path, monkeypatch, depth=_FakeDepth(boom=True), mid="m_boom")
    assert led.buy("600000", 10.30, 100, as_of="2026-09-08")["status"] == "ok"
    r = trade_forensics.read_recent(str(tmp_path))[0]
    assert r["depth"]["source"] == "unavailable"
    assert "盘口服务挂了" in r["depth"]["error"]


    led2, _ = _ledger(tmp_path, monkeypatch, depth=None, mid="m_nodepth")
    assert led2.buy("600001", 10.30, 100, as_of="2026-09-08")["status"] == "ok"
    r2 = trade_forensics.read_recent(str(tmp_path), model_id="m_nodepth")[0]
    assert r2["depth"]["source"] == "unavailable" and r2["depth"]["error"]


def test_forensics_never_leaks_into_ledger_or_outbox(tmp_path, monkeypatch):
    '棘轮: 取证绝不进账本成交记录, 也绝不进 outbox 动作'
    led, acc = _ledger(tmp_path, monkeypatch, depth=_FakeDepth(), mid="m_leak")
    led.buy("600000", 10.30, 100, as_of="2026-09-08")

    trade = acc.state["trades"][-1]
    assert "forensics" not in trade, f"取证泄漏进账本成交记录: {sorted(trade)}"
    assert "gate" not in trade and "depth" not in trade
    action = led.actions[-1]
    assert "forensics" not in action, f"取证泄漏进 outbox 动作: {sorted(action)}"
    assert "gate" not in action and "depth" not in action

    assert trade_forensics.read_recent(str(tmp_path), model_id="m_leak")


def test_daily_route_threads_depth_service_through_to_forensics(tmp_path, monkeypatch):
    '`run_model_daily(depth_service=...)` 到真正落盘取证的 `depth` 块中间隔着'
    from datetime import date
    from types import SimpleNamespace

    from app.services import model_runner as mr
    from app.services.quant_models import Genome, ModelMetrics, QuantModel

    class _Eng:
        def run(self, sid, target, params=None):
            return SimpleNamespace(rows=[{"symbol": "600000", "close": 10.0,
                                          "name": "浦发银行", "score": 88}])

        def get(self, sid):
            return SimpleNamespace(meta={"name": sid})

    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({c: 9.5 for c in codes}, ""))
    m = QuantModel(id="m_daily_depth", name="日线取证用例", source="test",
                   genome=Genome(strategy_id="example_boll_breakout", params={},
                                 max_positions=5, max_exposure_pct=0.8),
                   metrics=ModelMetrics(), listed=True, initial_capital=1_000_000.0)
    r = mr.run_model_daily(m, data_dir=str(tmp_path), strategy_engine=_Eng(),
                           last_prices={"600000": 10.0}, as_of=date(2026, 9, 9),
                           depth_service=_FakeDepth())
    assert any(a["side"] == "BUY" for a in r["actions"]), "场景本身失效了(应成交)"

    recs = trade_forensics.read_recent(str(tmp_path), model_id="m_daily_depth")
    assert recs and recs[0]["depth"]["source"] == "single", (
        "日线路径的 depth_service 没有传到取证里, 说明 extra 透传链路某一层断了")
    assert recs[0]["depth"]["bid_vols"][0] == 52000.0


def test_rebalance_route_threads_depth_service_through_to_forensics(tmp_path, monkeypatch):
    """模拟调仓把深度服务传到成交取证。"""
    from datetime import date

    from app.services.quant_models import Genome, QuantModel
    from app.services.rebalance_coordinator import execute

    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({c: 9.5 for c in codes}, ""))
    m = QuantModel(id="m_rb_depth", name="调仓取证用例", source="test",
                   genome=Genome(strategy_id="test_portfolio",
                                 params={"engine": "external_rebalance"}, max_positions=2),
                   initial_capital=300_000.0, status="running")
    result = execute(tmp_path, m, [{"code": "600000"}], {"600000": 10.0},
                     date.today().isoformat(), exposure=1.0, depth_service=_FakeDepth())
    assert result["bought"] == 1, result

    recs = trade_forensics.read_recent(str(tmp_path), model_id="m_rb_depth")
    assert recs, "组合调仓这轮应该有成交才能验证取证——场景本身失效了"
    assert recs[0]["depth"]["source"] == "single", (
        "组合调仓路径的 depth_service 没有传到取证里, 说明 extra 透传链路某一层断了")


def test_forensics_failure_never_blocks_the_trade(tmp_path, monkeypatch):
    """取证落盘失败不许阻断交易 —— 与 decision_log 同一条纪律。"""
    led, acc = _ledger(tmp_path, monkeypatch, depth=_FakeDepth(), mid="m_iofail")

    def _boom(*a, **kw):
        raise OSError("磁盘满")
    monkeypatch.setattr(trade_forensics, "record", _boom)
    res = led.buy("600000", 10.30, 100, as_of="2026-09-08")
    assert res["status"] == "ok", "取证失败把交易带崩了"
    assert len(acc.state["trades"]) == 1
