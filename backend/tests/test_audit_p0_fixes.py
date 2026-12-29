from __future__ import annotations

import pytest

from app.services import universe
from app.services.paper_account import PaperAccount, fee_detail, max_affordable_qty


@pytest.mark.parametrize("cash,price", [
    (500000, 9.97), (500000, 18.03), (200000, 10.0), (30000, 5.0),
    (100000, 12.5), (500000, 7.13), (50000, 8.0), (1050, 10.0),
])
def test_max_affordable_qty_is_actually_affordable(tmp_path, cash, price):
    """算出来的量必须真的买得进 —— 这正是原来 8 组里 2 组失败的地方。"""
    acc = PaperAccount(tmp_path, initial_cash=cash, account_id=f"a{int(price*100)}")
    acc.state["cash"] = float(cash)
    acc._save()
    qty = max_affordable_qty(cash, price)
    if qty < 100:
        return
    r = PaperAccount(tmp_path, initial_cash=cash,
                     account_id=f"a{int(price*100)}").buy("600000", price, qty)
    assert r["status"] == "ok", f"cash={cash} price={price} qty={qty} → {r.get('reason')}"


def test_max_affordable_qty_is_maximal(tmp_path):
    """不能过度保守: 再加一手就该买不起。"""
    cash, price = 100000.0, 12.5
    qty = max_affordable_qty(cash, price)
    over = qty + 100
    assert over * price + fee_detail("BUY", over * price)["total"] > cash


def test_margin_follows_fee_rate_change(monkeypatch):
    """费率改了余量自动跟随 —— 不再出现"改费率忘改余量"。"""
    from app.services import paper_account as pa

    base = max_affordable_qty(100000.0, 10.0)
    monkeypatch.setattr(pa, "IMPACT_COST_RATE", 0.01)
    higher_cost = max_affordable_qty(100000.0, 10.0)
    assert higher_cost < base, "费率翻倍后可买量应下降, 说明余量是算出来的不是写死的"


def test_follow_engine_delegates_to_single_source():
    """跟随投递的可买量必须与账户口径一致, 否则算出来的量下不进去。"""
    from app.services.follow_engine import _affordable_lots

    for cash, price in [(500000, 9.97), (500000, 18.03), (200000, 10.0)]:
        assert _affordable_lots(cash, price) == max_affordable_qty(cash, price, "BUY")


def test_model_runner_uses_universe_not_hardcoded_boards():
    """model_runner 必须走 universe, 不再硬编码板块 —— 且北交所要被挡住。"""
    import inspect

    from app.services import model_runner
    src = inspect.getsource(model_runner)
    assert "universe.in_tradable" in src, "日线模型下单未接入 universe"
    assert '("300", "301")' not in src, "仍有硬编码创业板判断"
    assert '("688", "689")' not in src, "仍有硬编码科创板判断"


@pytest.mark.parametrize("code,expect,why", [
    ("833333", False, "北交所: 默认 tradable.bse=False, 而硬编码版本完全没有北交所判断"),
    ("430047", False, "北交所"),
    ("688001", False, "科创板: 默认 tradable.star=False(非kc50成分)"),
    ("300750", True, "创业板: 资金足额可买"),
    ("600000", True, "沪主板"),
])
def test_universe_blocks_what_hardcode_allowed(code, expect, why):

    assert universe.in_tradable(code, capital=1_000_000) is expect, why


def test_drawdown_baseline_uses_account_not_model(tmp_path):

    from app.services.risk_gateway import RiskGateway


    acc = PaperAccount(tmp_path, initial_cash=30000.0, account_id="model_x")
    acc.buy("600000", 10.0, 2000)
    real_total = acc.snapshot({"600000": 10.0})["total_asset"]

    rg = RiskGateway({"max_positions": 5})


    order = {"side": "BUY", "code": "000001", "qty": 300, "price": 10.0}
    positions = [{"code": c, **p} for c, p in acc.state["positions"].items()]


    bad = rg.evaluate_order(
        account={"total_asset": real_total, "initial_cash": 500000.0, "cash": acc.state["cash"]},
        positions=positions, order=order)

    good = rg.evaluate_order(
        account={"total_asset": real_total,
                 "initial_cash": float(acc.state["initial_cash"]),
                 "cash": acc.state["cash"]},
        positions=positions, order=order)


    assert bad.get("approved") is False, \
        f"用模型档位当基线本应触发回撤限制(说明该场景确实危险), 实际 {bad.get('reasons')}"
    assert any("回撤" in str(r) for r in bad.get("reasons", [])), bad.get("reasons")
    assert good.get("approved") is True, f"用账户自身基线不该被拒: {good.get('reasons')}"


def test_risk_baseline_wired_in_public_order_paths():
    '所有公开下单路径都必须经 `risk_gateway.account_view` 构造账户视图'
    import inspect

    from app.services import bar_nn_live, model_runner, risk_gateway
    for mod in (model_runner, bar_nn_live):
        src = inspect.getsource(mod)
        assert "account_view(" in src, f"{mod.__name__} 没走 account_view 构造风控账户视图"
    gw = inspect.getsource(risk_gateway)
    assert 'state.get("initial_cash")' in gw, "account_view 未从账户读回撤基线"
    assert "observe_equity" in gw, "account_view 未推进权益高水位(回撤闸会退化回旧口径)"
