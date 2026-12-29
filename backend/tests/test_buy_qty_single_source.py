from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.services.model_runner import DailyRoute
from app.services.model_runtime import RunContext, RuntimeLedger
from app.services.paper_account import PaperAccount, fee_detail, max_affordable_qty
from app.services.quant_models import ModelStore

CODE = "600000"
PRICE = 10.0


def _model(dd: Path, capital: float):
    from app.services.quant_models import Genome, ModelMetrics, QuantModel

    m = QuantModel(
        id="m_qtytest", name="qty单一真源用例", source="test",
        genome=Genome(strategy_id="s_test", params={},
                      holding_days=5, max_positions=1, max_exposure_pct=1.0),
        metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
        initial_capital=capital)
    ModelStore(str(dd)).save(m)
    return m


def _run_buy(dd: Path, cash: float, capital: float, monkeypatch):
    """跑一次 _buy_signals, 返回 (风控看到的qty列表, 账本成交列表)。"""
    m = _model(dd, capital)
    acc = PaperAccount(str(dd), initial_cash=cash, account_id=f"model_{m.id}")
    acc.state["cash"] = cash
    acc._save()

    seen: list[int] = []
    import app.services.risk_gateway as rg

    class _Gate:
        def __init__(self, *a, **k):
            pass

        def evaluate_order(self, *, account, positions, order):
            seen.append(int(order["qty"]))
            return {"approved": True, "reasons": []}

    monkeypatch.setattr(rg, "RiskGateway", _Gate)

    route = DailyRoute(strategy_engine=None, names={CODE: "测试股"})
    ledger = RuntimeLedger(str(dd), m, acc)
    ctx = RunContext(data_dir=str(dd), as_of=date(2026, 8, 6),
                     last_prices={CODE: PRICE})
    route._buy_signals(m, ctx, ledger, rows=[{"symbol": CODE, "score": 1.0}],
                       held_codes=set(), slots=1)
    trades = json.loads((dd / "paper" / f"model_{m.id}.json")
                        .read_text(encoding="utf-8")).get("trades", [])
    return seen, trades


def test_executed_qty_is_the_risk_approved_qty(tmp_path, monkeypatch):
    """现金刚好卡在"裸金额买得起、加手续费买不起"那一手上 —— 缺陷正好在这里显形。"""


    cash = 2 * 100 * PRICE + fee_detail("BUY", 2 * 100 * PRICE)["total"] - 1.0
    seen, trades = _run_buy(tmp_path, cash, capital=cash, monkeypatch=monkeypatch)

    assert seen, "风控没被调用"
    assert len(trades) == 1, f"应该成交一笔(含费余量算对就买得起), 实际: {trades}"
    assert trades[0]["qty"] == seen[-1], (
        f"成交量 {trades[0]['qty']} != 送进风控的量 {seen[-1]} —— "
        "风控通过的不是下的那一单")

    assert trades[0]["qty"] == max_affordable_qty(cash, PRICE)


def test_unaffordable_lot_never_bypasses_risk_gateway(tmp_path, monkeypatch):
    """买不起一手时: 不许出现"风控没看过却下了单"。

    旧实现在这里最危险 —— `qty_est<100` 让风控整段被跳过, 而随后重算的 qty 可能
    ≥100 直送账本。
    """

    cash = 100 * PRICE + 0.5
    assert max_affordable_qty(cash, PRICE) == 0, "用例前提: 含费买不起一手"
    seen, trades = _run_buy(tmp_path, cash, capital=cash, monkeypatch=monkeypatch)

    assert trades == [], f"买不起一手却成交了: {trades}"

    for q in seen:
        assert q >= 100, f"送进风控的量 {q} 不足一手, 说明判空的位置不对"


@pytest.mark.parametrize("cash", [30_000.0, 123_456.0, 1_000_000.0])
def test_qty_identity_holds_across_cash_levels(tmp_path, monkeypatch, cash):

    seen, trades = _run_buy(tmp_path, cash, capital=cash, monkeypatch=monkeypatch)
    assert len(trades) == 1
    assert trades[0]["qty"] == seen[-1]
