from __future__ import annotations

from app.services.follow_engine import _read_outbox, _sync_buy, rebuild_outbox
from app.services.model_runner import _actions_path
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel


def _model(mid="msnap", cap=30000.0) -> QuantModel:
    return QuantModel(id=mid, name="快照测试", source="evolution",
                      genome=Genome(strategy_id="s"), initial_capital=cap, listed=True)


def test_sell_meta_persisted_to_ledger_and_recovered(tmp_path):
    """账本 sell 记录带 sell_ratio; 清空 outbox 后 rebuild_outbox 原样恢复。"""
    m = _model()
    macc = PaperAccount(tmp_path, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    macc.buy("600001", 10.0, 1000, name="股票600001", as_of="2000-01-01", allow_history=True)
    macc.settle_t1()

    r = macc.sell("600001", 12.0, 400, as_of="2000-01-02", source_action_id="a1",
                  meta={"model_qty_before": 1000, "sell_ratio": 0.4}, allow_history=True)
    assert r["status"] == "ok"
    assert r["trade"]["sell_ratio"] == 0.4


    p = _actions_path(tmp_path, m.id)
    if p.exists():
        p.unlink()
    n = rebuild_outbox(tmp_path, m)
    assert n == 1
    acts = [a for _, a in _read_outbox(tmp_path, m.id)]
    a1 = next(a for a in acts if a.get("action_id") == "a1")
    assert a1["sell_ratio"] == 0.4
    assert a1["model_qty_before"] == 1000


def test_buy_meta_persisted_and_recovered(tmp_path):
    m = _model(mid="msnapb")
    macc = PaperAccount(tmp_path, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    r = macc.buy("600002", 10.0, 500, name="股票600002", as_of="2000-01-02",
                 source_action_id="b1", meta={"buy_weight": 0.25}, allow_history=True)
    assert r["trade"]["buy_weight"] == 0.25
    p = _actions_path(tmp_path, m.id)
    if p.exists():
        p.unlink()
    rebuild_outbox(tmp_path, m)
    acts = [a for _, a in _read_outbox(tmp_path, m.id)]
    b1 = next(a for a in acts if a.get("action_id") == "b1")
    assert b1["buy_weight"] == 0.25


def test_sync_buy_uses_snapshot_weight_not_model_total(tmp_path):
    """带 buy_weight 的动作: 按快照权重买, 与传入的 model_total 无关。"""
    uacc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="u1")
    action = {"code": "600003", "price": 10.0, "qty": 1000, "buy_weight": 0.3}

    status = _sync_buy(uacc, action, model_total=1_000_000.0,
                       prices={"600003": 10.0}, as_of="2000-01-02")
    assert status == "delivered"
    qty = uacc.state["positions"]["600003"]["qty"]

    assert qty == 3000


def test_sync_buy_legacy_without_weight_falls_back(tmp_path):
    """旧动作无 buy_weight: 回退用 model_total 反推。"""
    uacc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="u2")
    action = {"code": "600004", "price": 10.0, "qty": 1000}
    status = _sync_buy(uacc, action, model_total=100000.0,
                       prices={"600004": 10.0}, as_of="2000-01-02")
    assert status == "delivered"

    assert uacc.state["positions"]["600004"]["qty"] == 1000
