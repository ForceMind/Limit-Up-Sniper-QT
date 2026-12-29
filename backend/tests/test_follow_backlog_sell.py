'跟单分批卖: 按动作快照的 sell_ratio 投递, 不从模型最终态反推(评审 #6 根治)'
from __future__ import annotations

from app.services.follow_engine import _sync_sell
from app.services.paper_account import PaperAccount


def _acct_with_position(tmp_path, aid, code, px, qty):
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id=aid)
    acc.buy(code, px, qty, name=f"股票{code}", as_of="2000-01-01", allow_history=True)
    acc.settle_t1()
    return acc


def test_snapshot_ratio_first_sell_not_treated_as_clearance(tmp_path):
    """模型最终态已清仓(macc 无此仓), 但带 sell_ratio=0.4 的首笔应只卖 40%。"""
    uacc = _acct_with_position(tmp_path, "u1", "600001", 12.0, 900)
    macc = PaperAccount(tmp_path, initial_cash=30000.0, account_id="m1")

    action = {"side": "SELL", "code": "600001", "price": 12.0, "qty": 400,
              "action_id": "a1", "sell_ratio": 0.4}
    status = _sync_sell(uacc, action, macc, as_of="2000-01-02")

    assert status == "delivered"
    left = uacc.state["positions"].get("600001", {}).get("qty", 0)
    assert left == 900 - int(900 * 0.4 / 100) * 100
    assert left > 0, "首笔卖40%被误判成清仓 = 未修复"


def test_snapshot_ratio_clearance(tmp_path):
    """sell_ratio≈1.0 → 用户清仓(含零股)。"""
    uacc = _acct_with_position(tmp_path, "u2", "600002", 12.0, 900)
    macc = PaperAccount(tmp_path, initial_cash=30000.0, account_id="m2")
    action = {"side": "SELL", "code": "600002", "price": 15.0, "qty": 600,
              "action_id": "a2", "sell_ratio": 1.0}
    status = _sync_sell(uacc, action, macc, as_of="2000-01-03")
    assert status == "delivered"
    assert "600002" not in uacc.state["positions"]


def test_legacy_action_without_ratio_falls_back(tmp_path):
    """旧 outbox 动作(无 sell_ratio): 回退到从 macc 反推, 单笔仍准确。"""
    uacc = _acct_with_position(tmp_path, "u3", "600003", 12.0, 900)

    macc = _acct_with_position(tmp_path, "m3", "600003", 10.0, 600)
    action = {"side": "SELL", "code": "600003", "price": 12.0, "qty": 400,
              "action_id": "a3"}
    status = _sync_sell(uacc, action, macc, as_of="2000-01-02")
    assert status == "delivered"
    left = uacc.state["positions"].get("600003", {}).get("qty", 0)

    assert left == 900 - int(900 * 0.4 / 100) * 100
