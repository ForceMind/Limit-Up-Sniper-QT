'风控网关回归(梳理P1#7 测试补盲: risk_gateway 是交易安全件, 之前零测试)'
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.risk_gateway import RiskGateway, log_rejection, read_rejections


def _acc(total=1_000_000, cash=1_000_000, init=1_000_000):
    return {"total_asset": total, "cash": cash, "initial_cash": init}


def _buy(code="600519", qty=100, price=100.0):
    return {"side": "BUY", "code": code, "qty": qty, "price": price}


def test_normal_buy_approved():
    r = RiskGateway().evaluate_order(account=_acc(), positions=[], order=_buy())
    assert r["approved"] is True and r["reasons"] == []


def test_invalid_inputs_rejected():
    rg = RiskGateway()
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "HOLD", "code": "x", "qty": 1, "price": 1})["approved"]
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "BUY", "code": "", "qty": 1, "price": 1})["approved"]
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "BUY", "code": "x", "qty": 0, "price": 1})["approved"]
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "BUY", "code": "x", "qty": 1, "price": -1})["approved"]


def test_account_drawdown_blocks_new_position():
    '没有 peak_asset 记录时(存量账户)口径与旧实现一致: 峰值播种成 max(初始, 当前)'

    r = RiskGateway().evaluate_order(account=_acc(total=650_000, cash=50_000, init=1_000_000),
                                     positions=[], order=_buy(qty=100, price=100))
    assert not r["approved"]
    assert any("回撤" in x for x in r["reasons"])

    r2 = RiskGateway().evaluate_order(account=_acc(total=760_000, cash=50_000, init=1_000_000),
                                      positions=[], order=_buy(qty=100, price=100))
    assert r2["approved"]


def test_default_drawdown_threshold_preserves_clearance():
    """校验公开模拟默认阈值及低于阈值的合成账户。"""
    from app.services.risk_gateway import DEFAULT_RISK_RULES
    thr = DEFAULT_RISK_RULES["max_account_drawdown_pct"]
    assert thr >= 27.0
    natural = RiskGateway().evaluate_order(
        account={"total_asset": 760_000, "initial_cash": 1_000_000,
                 "cash": 50_000, "peak_asset": 1_000_000},
        positions=[], order=_buy(qty=100, price=100))
    assert natural["approved"], "低于回撤阈值的模拟账户应允许开仓"


def test_drawdown_is_measured_from_peak_not_from_initial():

    acc = {"total_asset": 1_050_000, "initial_cash": 1_000_000, "cash": 50_000,
           "peak_asset": 1_600_000}
    r = RiskGateway().evaluate_order(account=acc, positions=[], order=_buy(price=100))
    assert not r["approved"] and any("回撤" in x for x in r["reasons"]), \
        "净值高于初始但距峰值已 -34%, 旧口径判不出来 —— 这正是本次要修的"

    old = RiskGateway().evaluate_order(
        account={k: v for k, v in acc.items() if k != "peak_asset"},
        positions=[], order=_buy(price=100))
    assert old["approved"]


def test_drawdown_gate_recovers_when_equity_climbs_back():
    """净值回升后自动恢复开仓。使用低现金占比避免触发仓位释放条件。"""
    rg = RiskGateway()
    peak = 1_000_000.0
    fell = rg.evaluate_order(
        account={"total_asset": 650_000, "initial_cash": 1_000_000,
                 "cash": 50_000, "peak_asset": peak},
        positions=[], order=_buy(price=100))
    assert not fell["approved"] and any("回撤" in x for x in fell["reasons"])

    back = rg.evaluate_order(
        account={"total_asset": 750_000, "initial_cash": 1_000_000,
                 "cash": 50_000, "peak_asset": peak},
        positions=[], order=_buy(price=100))
    assert back["approved"], "净值回到阈值内仍被拒 = 闸门不可恢复"


def test_drawdown_gate_releases_after_account_drifted_to_cash():
    """清仓后使用当前仓位解除回撤造成的开仓限制。"""
    rg = RiskGateway()
    peak = 1_000_000.0

    invested = {"total_asset": 650_000, "initial_cash": 1_000_000,
                "cash": 50_000, "peak_asset": peak}
    assert not rg.evaluate_order(account=invested, positions=[],
                                 order=_buy(price=100))["approved"]

    drifted = {**invested, "cash": 650_000}
    ok = rg.evaluate_order(account=drifted, positions=[], order=_buy(price=100))
    assert ok["approved"], (
        "漂成现金后仍被拒 = 永久冻结: 现金不会涨, 净值再也回不到阈值内, "
        "外部只表现为「这个模型没信号了」")


    frozen_forever = RiskGateway({"drawdown_gate_exposure_floor_pct": 0.0}).evaluate_order(
        account=drifted, positions=[], order=_buy(price=100))
    assert not frozen_forever["approved"], "对照组没复现出自锁 —— 这条测试没有对照意义"


def test_drawdown_gate_still_blocks_a_heavily_invested_account():

    rg = RiskGateway()
    base = {"initial_cash": 1_000_000, "peak_asset": 1_000_000.0, "total_asset": 650_000}

    def _verdict(cash):
        return rg.evaluate_order(account={**base, "cash": cash}, positions=[],
                                 order=_buy(price=100))["approved"]

    assert not _verdict(65_000), "仓位 90% 时被放行 = 深度回撤里继续加仓"
    assert not _verdict(585_000), "仓位 10% 正好在线上 → 判据是 >=, 应拦"
    assert _verdict(590_000), "仓位 9.2% 已在释放线下, 应放行"


    small = {"total_asset": 19_500, "initial_cash": 30_000, "peak_asset": 30_000.0}
    assert not rg.evaluate_order(account={**small, "cash": 1_950}, positions=[],
                                 order=_buy(qty=100, price=15))["approved"]
    assert rg.evaluate_order(account={**small, "cash": 19_000}, positions=[],
                             order=_buy(qty=100, price=15))["approved"]


def test_drawdown_gate_release_requires_proof_of_de_risking():
    '拿不到现金字段时**按满仓处理**(照拦)'
    from app.services.risk_gateway import rejected_codes

    r = RiskGateway().evaluate_order(
        account={"total_asset": 650_000, "initial_cash": 1_000_000, "peak_asset": 1_000_000.0},
        positions=[], order=_buy(price=100))
    assert "account_drawdown_limit" in rejected_codes(r), \
        "缺现金字段就免掉回撤闸 = 少拼一个字段风控静默失效"

    r2 = RiskGateway().evaluate_order(
        account={"total_asset": 0, "cash": 500_000, "initial_cash": 1_000_000,
                 "peak_asset": 1_000_000.0},
        positions=[], order=_buy(price=100))
    assert rejected_codes(r2) == {"account_drawdown_limit"}, \
        f"总资产估不出来时闸门被放开了(或拒在了别的规则上): {r2['reasons']}"


def test_drawdown_gate_rebuild_is_self_limiting():
    """使用合成持仓与订单验证恢复开仓受到仓位释放线限制。"""
    rg = RiskGateway()
    total, cash, peak = 240_000.0, 240_000.0, 400_000.0
    filled = 0
    for _ in range(30):
        res = rg.evaluate_order(
            account={"total_asset": total, "cash": cash, "initial_cash": total,
                     "peak_asset": peak},
            positions=[], order=_buy(qty=800, price=10))
        if not res["approved"]:
            break
        cash -= 8_000.0
        filled += 1
    assert filled == 3, f"应在仓位够到 10% 时立刻停(实际成交 {filled} 笔)"
    assert (total - cash) / total <= 0.15, "回撤期仓位越过了释放线 + 一笔的量级"


def test_drawdown_gate_does_not_block_selling():
    """回撤闸只判买单 —— 拦卖单等于"回撤最深时平不掉仓", 是"冻死出不来"的另一种形态。"""
    r = RiskGateway().evaluate_order(
        account={"total_asset": 500_000, "initial_cash": 1_000_000,
                 "cash": 100_000, "peak_asset": 1_000_000},
        positions=[{"code": "600519", "qty": 100, "available_qty": 100}],
        order={"side": "SELL", "code": "600519", "qty": 100, "price": 100})
    assert r["approved"], "回撤 -50% 时卖单被拒 —— 有仓平不掉"


def test_min_commission_drag_blocks_tiny_orders():
    """最低佣金摊薄超上限时拒绝买单，同时允许卖出。"""
    from app.services.risk_gateway import rejected_codes
    rg = RiskGateway()
    r = rg.evaluate_order(account=_acc(), positions=[],
                          order={"side": "BUY", "code": "600519", "qty": 100, "price": 6.0})
    assert not r["approved"] and "min_fee_drag" in rejected_codes(r)
    assert any("摊薄" in x for x in r["reasons"]), "拒单原因必须写明是被哪条拦的"
    ok = rg.evaluate_order(account=_acc(), positions=[],
                           order={"side": "BUY", "code": "600519", "qty": 100, "price": 20.0})
    assert ok["approved"], "满仓预算的整仓单被拦掉 = 把整个资金档停了"

    sell = rg.evaluate_order(
        account=_acc(), positions=[{"code": "600519", "qty": 100, "available_qty": 100}],
        order={"side": "SELL", "code": "600519", "qty": 100, "price": 6.0})
    assert sell["approved"]


def test_min_commission_drag_scales_across_capital_tiers():
    """最低佣金高于比例佣金时，按成交金额计算增量成本。"""
    from app.services.paper_account import min_commission_drag_bp
    assert min_commission_drag_bp(10_000) == pytest.approx(2.5)
    assert min_commission_drag_bp(2_000) == pytest.approx(22.5)
    assert min_commission_drag_bp(600) == pytest.approx(80.8333, abs=0.1)
    assert min_commission_drag_bp(20_000) == 0.0
    assert min_commission_drag_bp(0) == float("inf")


def test_slot_budget_headroom_flags_the_silent_landmine():
    """校验每仓预算余量及最小可用预算边界。"""
    from app.services.risk_gateway import slot_budget_headroom
    ok = slot_budget_headroom(10_000)
    assert ok["ok"] and ok["drag_bp"] == pytest.approx(2.5)
    tight = slot_budget_headroom(2_000)
    assert tight["ok"] and tight["headroom_x"] == pytest.approx(35 / 22.5, rel=1e-6)
    bad = slot_budget_headroom(900)
    assert not bad["ok"] and bad["drag_bp"] > 35

    m = bad["min_viable_per_slot"]
    assert m == pytest.approx(1333.33, abs=0.01)
    from app.services.paper_account import min_commission_drag_bp
    assert min_commission_drag_bp(m) == pytest.approx(35.0, abs=1e-6)
    assert min_commission_drag_bp(m * 0.99) > 35.0
    assert int(32_500 / m) == 24


def test_slot_budget_warning_names_cause_and_fix(caplog):
    """不 ok 时必须**说出来**: 日志要带模型标识、实际 bp、门槛、以及怎么改。"""
    import logging

    from app.services.risk_gateway import warn_if_slot_budget_starved
    with caplog.at_level(logging.WARNING):
        h = warn_if_slot_budget_starved(30_000 / 25, who="模型 m_x(资金档 30000 / in_rank 25)")
    assert not h["ok"]
    msg = caplog.text
    assert "m_x" in msg and "没信号" in msg and "1333" in msg, \
        f"告警没写清后果/修法, 等于让它继续静默: {msg}"

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        warn_if_slot_budget_starved(10_000, who="模型 m_ok")
    assert caplog.text == ""


def test_max_positions_limit():
    positions = [{"code": f"00000{i}", "qty": 100, "available_qty": 100} for i in range(8)]

    r = RiskGateway().evaluate_order(account=_acc(), positions=positions, order=_buy(code="600519"))
    assert not r["approved"] and any("持仓数" in x for x in r["reasons"])

    r2 = RiskGateway().evaluate_order(account=_acc(), positions=positions, order=_buy(code="000001"))
    assert all("持仓数" not in x for x in r2["reasons"])


def test_cash_limit():
    r = RiskGateway().evaluate_order(account=_acc(cash=5_000),
                                     positions=[], order=_buy(qty=100, price=100))
    assert not r["approved"] and any("可用资金" in x for x in r["reasons"])


def test_single_position_concentration():

    r = RiskGateway().evaluate_order(account=_acc(total=1_000_000, cash=1_000_000),
                                     positions=[], order=_buy(qty=6000, price=100))
    assert not r["approved"] and any("单票" in x for x in r["reasons"])


def test_sell_exceeds_available_t1():
    positions = [{"code": "600519", "qty": 200, "available_qty": 100}]
    r = RiskGateway().evaluate_order(account=_acc(), positions=positions,
                                     order={"side": "SELL", "code": "600519", "qty": 200, "price": 100})
    assert not r["approved"] and any("可卖" in x for x in r["reasons"])

    r2 = RiskGateway().evaluate_order(account=_acc(), positions=positions,
                                      order={"side": "SELL", "code": "600519", "qty": 100, "price": 100})
    assert r2["approved"]


def test_custom_rules_override():
    rg = RiskGateway({"max_positions": 2})
    positions = [{"code": "000001", "qty": 100}, {"code": "000002", "qty": 100}]
    assert not rg.evaluate_order(account=_acc(), positions=positions, order=_buy(code="600519"))["approved"]


def test_single_position_limit_counts_existing_holding():
    '已持40%再买40%: 单看这一笔没超50%, 但加上已有持仓合计80%该拒'
    rg = RiskGateway()
    positions = [{"code": "600519", "qty": 4000, "cost_amount": 400_000.0}]
    r = rg.evaluate_order(account=_acc(total=1_000_000, cash=600_000),
                          positions=positions,
                          order=_buy(code="600519", qty=4000, price=100))
    assert not r["approved"] and any("单票" in x for x in r["reasons"])


def test_single_position_limit_ignores_other_codes_existing_holding():
    """已有持仓是**别的**代码时不该被算进这一票的集中度(回归: 别误伤正常加仓)。"""
    rg = RiskGateway()
    positions = [{"code": "000001", "qty": 4000, "cost_amount": 400_000.0}]
    r = rg.evaluate_order(account=_acc(total=1_000_000, cash=600_000),
                          positions=positions,
                          order=_buy(code="600519", qty=4000, price=100))
    assert r["approved"], r["reasons"]


def test_single_position_limit_reports_existing_plus_this_order():

    rg = RiskGateway()
    positions = [{"code": "600519", "qty": 4000, "cost_amount": 400_000.0}]
    r = rg.evaluate_order(account=_acc(total=1_000_000, cash=600_000),
                          positions=positions,
                          order=_buy(code="600519", qty=4000, price=100))
    reason = next(x for x in r["reasons"] if "单票" in x)
    assert "已持400000" in reason and "本笔400000" in reason


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nan_and_infinity_qty_or_price_rejected(bad):
    'NaN/Infinity 的 price/qty 不能悄悄绕过 invalid_amount 检查'
    rg = RiskGateway()
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "BUY", "code": "600519", "qty": bad, "price": 100})["approved"]
    assert not rg.evaluate_order(account=_acc(), positions=[],
                                 order={"side": "BUY", "code": "600519", "qty": 100, "price": bad})["approved"]


def test_nan_amount_falls_back_to_qty_times_price_not_bypassed():
    '`amount` 字段特殊: 有 `qty*price` 兜底默认值(不像 qty/price 本身兜底到0)'
    rg = RiskGateway()
    r = rg.evaluate_order(
        account=_acc(total=100_000, cash=100_000), positions=[],
        order={"side": "BUY", "code": "600519", "qty": 800, "price": 100,
               "amount": float("nan")})
    assert not r["approved"] and any("单票" in x for x in r["reasons"]), (
        "amount=NaN 应回退到 qty*price=80000, 仍要被单票限额正常拦下, "
        "不能因为原始字段是NaN就绕过检查")


def test_drawdown_fires_with_real_net_value():
    '评审R6 #3: 传真实净值(非固定initial_capital)时回撤风控能真正触发'

    r = RiskGateway().evaluate_order(
        account={"total_asset": 650_000, "initial_cash": 1_000_000, "cash": 50_000},
        positions=[], order=_buy(qty=100, price=100))
    assert not r["approved"] and any("回撤" in x for x in r["reasons"])

    r_bug = RiskGateway().evaluate_order(
        account={"total_asset": 1_000_000, "initial_cash": 1_000_000, "cash": 50_000},
        positions=[], order=_buy(qty=100, price=100))
    assert r_bug["approved"], "固定净值=初始 → 回撤恒0(这正是被修的bug)"


def test_model_runner_wires_real_net_value(tmp_path, monkeypatch):

    from datetime import date

    from app.services import model_runner as mr
    from app.services import risk_gateway
    from app.services.paper_account import PaperAccount
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

    dd = str(tmp_path)
    g = Genome(strategy_id="example_boll_breakout", params={}, max_positions=5, max_exposure_pct=0.8)
    model = QuantModel(id="m_dd", name="m", source="test", genome=g,
                       metrics=ModelMetrics(), listed=True, initial_capital=30000.0)
    ModelStore(dd).save(model)

    acc = PaperAccount(dd, initial_cash=30000.0, account_id="model_m_dd")
    acc.buy("600000", 10.0, 2000, name="浦发", as_of="2000-01-01", allow_history=True)
    acc.settle_t1()

    captured = {}
    real_eval = risk_gateway.RiskGateway.evaluate_order

    def _spy(self, *, account, positions, order):
        captured["total_asset"] = account.get("total_asset")
        captured["initial_cash"] = account.get("initial_cash")
        return real_eval(self, account=account, positions=positions, order=order)

    monkeypatch.setattr(risk_gateway.RiskGateway, "evaluate_order", _spy)

    class _Eng:
        def run(self, sid, target, params=None):
            return SimpleNamespace(rows=[{"symbol": "600519", "close": 8.0, "name": "x", "score": 88}])
        def get(self, sid):
            return SimpleNamespace(meta={"name": sid})


    mr.run_model_daily(model, data_dir=dd, strategy_engine=_Eng(),
                       last_prices={"600000": 8.0, "600519": 8.0}, as_of=date(2026, 7, 15))

    assert "total_asset" in captured, "风控应被调用(说明进了买入接线)"

    assert captured["total_asset"] != 30000.0, "传了固定 initial_capital = #3 未修(回撤恒0)"
    assert captured["initial_cash"] == 30000.0, "initial_cash 应为回撤基线"
    assert captured["total_asset"] < 30000.0, "亏损账户真净值应低于初始"


def test_rejection_log_roundtrip(tmp_path):
    rg = RiskGateway()
    res = rg.evaluate_order(account=_acc(cash=100), positions=[], order=_buy(qty=100, price=100))
    log_rejection(str(tmp_path), "model_x", _buy(qty=100, price=100), res)
    out = read_rejections(str(tmp_path))
    assert out["total"] == 1
    assert out["items"][0]["code"] == "600519"
    assert out["items"][0]["reasons"]


def test_log_rejection_writes_beijing_time_not_utc(tmp_path):
    """新记录直接写北京时间, 不是 UTC(截取小时分钟应该落在合理的交易时段)。"""
    import json as _json
    rg = RiskGateway()
    res = rg.evaluate_order(account=_acc(cash=100), positions=[], order=_buy(qty=100, price=100))
    log_rejection(str(tmp_path), "model_x", _buy(qty=100, price=100), res)
    p = tmp_path / "risk_rejections.jsonl"
    rec = _json.loads(p.read_text(encoding="utf-8").strip())
    assert rec["ts"].endswith("+08:00"), f"应写北京时区偏移, 实际: {rec['ts']!r}"


def test_legacy_utc_rejection_normalized_on_read(tmp_path):

    import json as _json
    p = tmp_path / "risk_rejections.jsonl"
    p.write_text(_json.dumps({
        "ts": "2026-07-29T01:30:00+00:00", "account": "model_x", "side": "BUY",
        "code": "600519", "qty": 100, "price": 100.0, "reasons": ["测试"],
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    out = read_rejections(str(tmp_path))
    assert out["items"][0]["ts"].startswith("2026-07-29T09:30:00"), out["items"][0]["ts"]


def test_date_filter_uses_beijing_date_not_utc_date(tmp_path):

    import json as _json
    p = tmp_path / "risk_rejections.jsonl"
    p.write_text(_json.dumps({
        "ts": "2026-07-28T23:00:00+00:00", "account": "model_x", "side": "BUY",
        "code": "600519", "qty": 100, "price": 100.0, "reasons": ["测试"],
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    assert read_rejections(str(tmp_path), date="2026-07-29")["total"] == 1
    assert read_rejections(str(tmp_path), date="2026-07-28")["total"] == 0
