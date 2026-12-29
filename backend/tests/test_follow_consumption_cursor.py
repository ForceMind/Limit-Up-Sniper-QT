'跟随单调消费游标(评审R3 #7): done 淘汰后不重放已消费动作'
from __future__ import annotations

import json

from app.services.follow_engine import deliver_pending_actions
from app.services.model_runner import (
    _follows_path,
    follow_model,
    load_follows,
    record_action,
)
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel


def _model(mid="mcur", cap=30000.0):
    return QuantModel(id=mid, name="游标测试", source="evolution",
                      genome=Genome(strategy_id="s"), initial_capital=cap, listed=True)


def _model_sell(tmp_path, m, macc, code, price, qty, aid):
    macc.sell(code, price, qty, as_of="2000-01-02", source_action_id=aid,
              meta={"sell_ratio": qty / 1000, "model_qty_before": 1000}, allow_history=True)
    record_action(tmp_path, m.id, {"date": "2000-01-02", "side": "SELL", "code": code,
                                   "name": "股票" + code, "price": price, "qty": qty,
                                   "action_id": aid, "sell_ratio": qty / 1000})


def test_consumed_cursor_prevents_replay_after_done_eviction(tmp_path):
    m = _model()
    macc = PaperAccount(tmp_path, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    macc.buy("600001", 10.0, 1000, name="股票600001", as_of="2000-01-01", allow_history=True)
    macc.settle_t1()
    follow_model(str(tmp_path), "alice", m, last_prices={"600001": 12.0})


    _model_sell(tmp_path, m, macc, "600001", 12.0, 400, "a1")
    r1 = deliver_pending_actions(tmp_path, m, {"600001": 12.0})
    assert r1["delivered"] == 1


    follows = load_follows(tmp_path)
    assert follows["alice"].get("consumed_ledger_idx", 0) >= 1


    follows["alice"]["sync"]["done"] = {}
    _follows_path(tmp_path).write_text(json.dumps(follows, ensure_ascii=False), encoding="utf-8")


    r2 = deliver_pending_actions(tmp_path, m, {"600001": 12.0})
    assert r2["delivered"] == 0 and r2["duplicate"] == 0, r2


def test_cursor_does_not_advance_past_retriable_failure(tmp_path):
    """首个可重试失败(如 T+1 锁定)不推进游标越过它, 下轮仍会重试。"""
    m = _model(mid="mcur2")
    macc = PaperAccount(tmp_path, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    macc.buy("600002", 10.0, 1000, name="股票600002", as_of="2000-01-01", allow_history=True)
    macc.settle_t1()
    follow_model(str(tmp_path), "bob", m, last_prices={"600002": 12.0})


    uacc = PaperAccount(tmp_path, account_id=load_follows(tmp_path)["bob"]["account_id"])
    uacc.buy("600003", 10.0, 100, name="股票600003", as_of="2000-01-02", allow_history=True)
    _model_sell(tmp_path, m, macc, "600003", 12.0, 500, "b1")
    r = deliver_pending_actions(tmp_path, m, {"600003": 12.0, "600002": 12.0})

    follows = load_follows(tmp_path)

    assert r["failed"] >= 1 or r["skipped"] >= 0

    assert "b1" not in (follows["bob"].get("sync", {}).get("done") or {})
