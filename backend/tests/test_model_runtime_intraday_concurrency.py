"""Exercise the shared paper runtime with synthetic intraday orders."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest

from app.services.model_runtime import ModelRuntime, RouteOutcome, RunContext
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel

CODE = "600010"
PRICE = 10.0
QUANTITY = 1000
CAPITAL = 100_000.0


class SyntheticIntradayRoute:
    name = "example_intraday"
    uses_daily_marker = False
    decision_audit = "none: 合成信号只用于测试模拟执行"

    def __init__(self, side):
        self.side = side

    def execute(self, model, ctx, ledger):
        position = ledger.account.state.get("positions", {}).get(CODE)
        if self.side == "BUY" and not position:
            assert ledger.buy(CODE, PRICE, QUANTITY, as_of=ctx.trade_date,
                              prev_close_hint=PRICE)["status"] == "ok"
        if self.side == "SELL" and position:
            assert ledger.sell(CODE, PRICE, QUANTITY, as_of=ctx.trade_date)["status"] == "ok"
        return RouteOutcome()


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_concurrent_intraday_order_is_written_once(tmp_path, side):
    model = QuantModel(
        id="m_example_tick", name="合成盘中模型", source="test",
        genome=Genome(strategy_id="example_intraday"), initial_capital=CAPITAL,
    )
    kwargs = {"initial_cash": CAPITAL, "account_id": f"model_{model.id}"}
    account = PaperAccount(tmp_path, **kwargs)
    if side == "SELL":
        assert account.buy(CODE, PRICE, QUANTITY)["status"] == "ok"
        account.mark_available(CODE)
    start_cash = account.state["cash"]
    ctx = RunContext(tmp_path, date.today(), {CODE: PRICE})
    barrier = Barrier(8)

    def run():
        barrier.wait(timeout=10)
        return ModelRuntime().run(model, ctx, SyntheticIntradayRoute(side))

    with ThreadPoolExecutor(max_workers=8) as workers:
        outcomes = [workers.submit(run) for _ in range(8)]
        assert sum(len(future.result(timeout=30).actions) for future in outcomes) == 1

    account = PaperAccount(tmp_path, **kwargs)
    trades = [trade for trade in account.state["trades"] if trade["side"] == side]
    assert len(trades) == 1 and trades[0]["qty"] == QUANTITY
    trade = trades[0]
    if side == "BUY":
        assert account.state["positions"][CODE]["qty"] == QUANTITY
        assert account.state["cash"] == pytest.approx(start_cash - trade["amount"] - trade["fee"])
    else:
        assert CODE not in account.state["positions"]
        assert account.state["cash"] == pytest.approx(start_cash + trade["amount"] - trade["fee"])
    outbox_path = tmp_path / "model_actions" / f"{model.id}.jsonl"
    actions = [json.loads(line) for line in outbox_path.read_text(encoding="utf-8").splitlines()]
    assert len(actions) == 1 and actions[0]["side"] == side and actions[0]["code"] == CODE
