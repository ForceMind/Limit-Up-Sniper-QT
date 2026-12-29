from __future__ import annotations

from app.services.follow_engine import _sync_buy, _sync_sell
from app.services.paper_account import PaperAccount


def test_sync_buy_recognizes_duplicate_even_when_cash_now_insufficient(tmp_path):
    uacc = PaperAccount(tmp_path, initial_cash=1100.0, account_id="u_dup_buy")
    action = {"action_id": "a1", "code": "600001", "price": 10.0, "qty": 100,
              "buy_weight": 1.0}
    r1 = uacc.buy("600001", 10.0, 100, source_action_id="a1", as_of="2026-09-07",
                  allow_history=True)
    assert r1["status"] == "ok"
    assert round(uacc.state["cash"], 2) == 93.75

    status = _sync_buy(uacc, action, model_total=1000.0, prices={"600001": 10.0},
                        as_of="2026-09-07")
    assert status == "duplicate", f"已成交的动作重试应识别为duplicate, 实际={status}"


def test_sync_sell_recognizes_duplicate_even_when_position_fully_cleared(tmp_path):
    macc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="m_dup_sell1")
    uacc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="u_dup_sell1")
    uacc.buy("600002", 10.0, 500, as_of="2026-09-01", allow_history=True)
    uacc.mark_available("600002")
    action = {"action_id": "s1", "code": "600002", "price": 12.0, "qty": 500,
              "sell_ratio": 1.0}
    r1 = uacc.sell("600002", 12.0, 500, source_action_id="s1", as_of="2026-09-07",
                   allow_history=True)
    assert r1["status"] == "ok"
    assert "600002" not in uacc.state["positions"]

    status = _sync_sell(uacc, action, macc, as_of="2026-09-07")
    assert status == "duplicate", f"已成交的清仓动作重试应识别为duplicate, 实际={status}"


def test_sync_sell_recognizes_duplicate_even_when_no_availability_left(tmp_path):
    """部分清仓场景: 卖完后仓位没被pop(qty>0), 但available_qty被耗尽到0——
    重试若先查T+1会误判成failed:t1_locked(可重试), 而这类失败会让消费循环
    永久停在这个动作上。"""
    macc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="m_dup_sell2")
    uacc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="u_dup_sell2")
    uacc.buy("600003", 10.0, 1000, as_of="2026-09-01", allow_history=True)
    uacc.mark_available("600003")
    uacc.buy("600003", 10.0, 500, as_of="2026-09-07", allow_history=True)
    assert uacc.state["positions"]["600003"]["qty"] == 1500
    assert uacc.state["positions"]["600003"]["available_qty"] == 1000

    action = {"action_id": "s2", "code": "600003", "price": 12.0, "qty": 1000,
              "sell_ratio": 1000 / 1500}
    r1 = uacc.sell("600003", 12.0, 1000, source_action_id="s2", as_of="2026-09-07",
                   allow_history=True)
    assert r1["status"] == "ok"
    pos = uacc.state["positions"]["600003"]
    assert pos["qty"] == 500 and pos["available_qty"] == 0

    status = _sync_sell(uacc, action, macc, as_of="2026-09-07")
    assert status == "duplicate", f"已成交的卖出重试应识别为duplicate, 实际={status}"


def test_mutation_checking_cash_before_idempotency_would_misjudge_as_retriable(tmp_path):
    """变异: 把 `_sync_buy` 打回本轮修复前的实现(先查现金再查幂等) → 上面第一个
    场景必须重新变成 failed:cash, 证明用例测到了这次修复的点子上。"""
    from app.services.follow_engine import _affordable_lots

    uacc = PaperAccount(tmp_path, initial_cash=1100.0, account_id="u_dup_buy_mut")
    action = {"action_id": "a1", "code": "600001", "price": 10.0, "qty": 100,
              "buy_weight": 1.0}
    uacc.buy("600001", 10.0, 100, source_action_id="a1", as_of="2026-09-07",
             allow_history=True)

    def _pre_fix_sync_buy(uacc, action, model_total, prices, as_of):
        price = float(action.get("price") or 0)
        mqty = int(action.get("qty") or 0)
        if price <= 0 or mqty <= 0 or model_total <= 0:
            return "skipped:bad_action"
        afford = _affordable_lots(float(uacc.state.get("cash", 0)), price)
        if afford < 100:
            return "failed:cash"
        return "unreachable_in_this_test"

    status = _pre_fix_sync_buy(uacc, action, model_total=1000.0,
                               prices={"600001": 10.0}, as_of="2026-09-07")
    assert status == "failed:cash", "还原的修复前实现必须复现误判, 否则本用例没测到点子上"

    status_fixed = _sync_buy(uacc, action, model_total=1000.0,
                             prices={"600001": 10.0}, as_of="2026-09-07")
    assert status_fixed == "duplicate", "修复后的真实实现必须先认出duplicate"
