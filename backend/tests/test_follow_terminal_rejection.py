'跟随投递: 永久性拒单必须是终态'
from __future__ import annotations

import json

import pytest

from app.services import universe as U
from app.services.follow_engine import _sync_buy
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _clear():
    U._cache.update(cfg=None, mtime=0.0)
    yield
    U._cache.update(cfg=None, mtime=0.0)


def _action(code, aid="a1", price=10.0, qty=1000):
    return {"action_id": aid, "code": code, "price": price, "qty": qty,
            "side": "BUY", "name": code, "buy_weight": 0.1}


def test_out_of_scope_buy_is_terminal_not_retryable(tmp_path):
    """北交所超出范围 → skipped:(终态), 不能是 failed:(会卡死整条流水线)。"""
    uacc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="user_x")
    st = _sync_buy(uacc, _action("833333"), 1_000_000.0, {}, "2026-07-29")
    assert st.startswith("skipped:"), f"永久拒单归成 {st} 会让投递流水线永久卡住"
    assert "北交所" in st


def test_cash_shortage_stays_retryable(tmp_path):
    """现金不足是**暂时性**的(等卖出回款), 必须仍是 failed: 以便下轮重试。"""
    uacc = PaperAccount(str(tmp_path), initial_cash=500.0, account_id="user_poor")
    st = _sync_buy(uacc, _action("600000"), 1_000_000.0, {}, "2026-07-29")
    assert st.startswith("failed:"), f"现金不足被判终态会让用户永久少一笔仓位: {st}"


def test_capital_gate_rejection_is_terminal(tmp_path):

    uacc = PaperAccount(str(tmp_path), initial_cash=30_000.0, account_id="user_small")
    st = _sync_buy(uacc, _action("300750", price=5.0, qty=100), 1_000_000.0, {},
                   "2026-07-29")
    assert st.startswith("skipped:") and "创业板" in st


def test_in_scope_buy_still_delivers(tmp_path):
    """主板正常标的不受影响(防止把准入做成一刀切)。"""
    uacc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="user_ok")
    assert _sync_buy(uacc, _action("600000"), 1_000_000.0, {}, "2026-07-29") == "delivered"


def test_terminal_flag_contract(tmp_path):
    """buy() 的契约: terminal 只标"重试也没用"的拒绝, 现金不足不带此标记。"""
    acc = PaperAccount(str(tmp_path), initial_cash=500.0, account_id="u1")
    r = acc.buy("600000", 10.0, 1000)
    assert r["status"] == "rejected" and not r.get("terminal")
    r2 = acc.buy("833333", 10.0, 100)
    assert r2["status"] == "rejected" and r2.get("terminal") is True


def test_pipeline_advances_past_terminal_action(tmp_path):
    """合成跟随账户遇到创业板资金门槛拒单后，仍可处理下一笔主板动作。"""
    from app.services import follow_engine as fe

    trade_date = "2026-03-09"
    growth_code, main_code = "300901", "600901"

    class _M:
        id = "m_f"
        initial_capital = 240_000.0


    macc = PaperAccount(str(tmp_path), initial_cash=_M.initial_capital, account_id="model_m_f")
    assert macc.buy(growth_code, 10.0, 1000, as_of=trade_date,
                    source_action_id="x1", allow_history=True)["status"] == "ok"
    assert macc.buy(main_code, 10.0, 2000, as_of=trade_date,
                    source_action_id="x2", allow_history=True)["status"] == "ok"

    (tmp_path / "follows.json").write_text(json.dumps({
        "u": {"model_id": "m_f", "account_id": "acc_u",
              "start_ledger_idx": 0, "consumed_ledger_idx": 0}}), encoding="utf-8")
    adir = tmp_path / "model_actions"
    adir.mkdir(parents=True, exist_ok=True)
    with (adir / "m_f.jsonl").open("w", encoding="utf-8") as f:
        for aid, code, q in (("x1", growth_code, 1000), ("x2", main_code, 2000)):
            f.write(json.dumps({"action_id": aid, "side": "BUY", "code": code,
                                "price": 10.0, "qty": q, "date": trade_date,
                                "buy_weight": (10.0 * q) / _M.initial_capital}) + "\n")


    (tmp_path / "paper").mkdir(parents=True, exist_ok=True)
    (tmp_path / "paper" / "acc_u.json").write_text(json.dumps({
        "cash": 24_000.0, "initial_cash": 24_000.0,
        "positions": {}, "trades": []}), encoding="utf-8")
    res = fe.deliver_pending_actions(tmp_path, _M(), {growth_code: 10.0, main_code: 10.0},
                                     trade_date)
    assert res["skipped"] >= 1, f"创业板门槛拒单应记终态跳过, 实得 {res}"
    assert res["delivered"] >= 1, f"后续主板动作必须仍被投递(流水线没卡住), 实得 {res}"
    assert res["failed"] == 0, f"不该有可重试失败(会卡住游标), 实得 {res}"
