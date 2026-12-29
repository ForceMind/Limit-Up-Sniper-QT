"""模拟调仓的目标顺序、去重和单票仓位上限。"""
from __future__ import annotations

from datetime import date

from app.services import rebalance_coordinator
from app.services.bar_nn_live import rebalance_to_targets
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel

CAPITAL = 300_000.0


def _model(mid="m_dup", max_positions=2):
    return QuantModel(
        id=mid, name=mid, source="test", status="running",
        genome=Genome(strategy_id="test_portfolio",
                      params={"engine": "external_rebalance"}, max_positions=max_positions),
        initial_capital=CAPITAL)


def test_duplicate_target_code_does_not_double_buy(tmp_path):
    """同一证券的不同代码写法只产生一笔成交。"""
    model = _model()
    targets = [{"code": "600000"}, {"code": "600000.SH"}]
    prices = {"600000": 100.0}

    result = rebalance_to_targets(tmp_path, model, targets, prices,
                                  date.today().isoformat(), prev_closes=prices)

    account = PaperAccount(tmp_path, initial_cash=CAPITAL, account_id=f"model_{model.id}")
    buys = [trade for trade in account.state["trades"] if trade["side"] == "BUY"]
    assert len(buys) == 1
    assert result["bought"] == 1
    qty = account.state["positions"]["600000"]["qty"]
    assert qty * prices["600000"] <= CAPITAL * 0.5


def test_three_duplicate_codes_each_bought_once(tmp_path):
    model = _model("m_dup3", max_positions=3)
    targets = [{"code": "600000"}, {"code": "600000"}, {"code": "600000"}, {"code": "600001"}]
    prices = {"600000": 100.0, "600001": 50.0}

    rebalance_to_targets(tmp_path, model, targets, prices, date.today().isoformat(),
                         prev_closes=prices)

    account = PaperAccount(tmp_path, initial_cash=CAPITAL, account_id=f"model_{model.id}")
    buys = [trade for trade in account.state["trades"] if trade["side"] == "BUY"]
    assert [trade["code"] for trade in buys] == ["600000", "600001"]


def test_target_order_preserved_after_dedup(tmp_path, monkeypatch):
    model = _model()
    prices = {"600001": 20.0, "600002": 20.0, "600003": 20.0}

    def fetch_prices(data_dir, models, codes):
        assert codes == set(prices)
        return prices, set(), prices

    monkeypatch.setattr(rebalance_coordinator, "fetch_prices", fetch_prices)
    batch = rebalance_coordinator.run_batch(
        None, tmp_path, [model], {model.id: ["SH.600003", "600001.SH", "600003", "600002"]},
        date.today().isoformat())

    account = PaperAccount(tmp_path, initial_cash=CAPITAL, account_id=f"model_{model.id}")
    assert [trade["code"] for trade in account.state["trades"]] == ["600003", "600001"]
    assert batch["results"][model.id]["skips"] == {"超过模型持仓数上限": 1}
