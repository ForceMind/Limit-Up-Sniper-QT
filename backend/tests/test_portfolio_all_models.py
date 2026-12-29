'持仓展示对**所有**交易模型开放'
from __future__ import annotations

from app.api.compat import _portfolio_payload
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, ModelMetrics, QuantModel


def _m(mid, strategy_id="news_driven", params=None, cap=100_000.0):
    return QuantModel(id=mid, name=mid, source="evolution",
                      genome=Genome(strategy_id=strategy_id, params=params or {},
                                    holding_days=3, max_positions=5),
                      metrics=ModelMetrics(), initial_capital=cap, status="running")


def _acc(tmp_path, mid, code="600000"):
    a = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=f"model_{mid}")
    a.buy(code, 10.0, 1000)
    return a


def test_plain_model_with_account_shows_holdings(tmp_path):
    """核心: 普通(遗传/盘中)模型有账户就该能看持仓。"""
    m = _m("m_ev")
    _acc(tmp_path, "m_ev")
    p = _portfolio_payload(m, tmp_path, request=None)
    assert p is not None, "普通模型有账户却看不到持仓"
    assert p["kind"] == "holdings"
    assert p["n_positions"] == 1 and p["positions"][0]["code"] == "600000"


def test_nn_model_still_labeled_portfolio(tmp_path):
    """NN 仍标 portfolio —— 它是目标权重调仓, 文案与逐笔买卖不同。"""
    m = _m("m_nn", strategy_id="bar_nn_portfolio",
           params={"engine": "external_rebalance"})
    _acc(tmp_path, "m_nn")
    assert _portfolio_payload(m, tmp_path, request=None)["kind"] == "portfolio"


def test_no_account_returns_none(tmp_path):
    """没账户 = 还没运作过, 不是"没有持仓概念" —— 返回 None 让前端 v-if 隐藏。"""
    assert _portfolio_payload(_m("m_never"), tmp_path, request=None) is None


def test_no_side_effect_for_accountless_model(tmp_path):
    """对无账户模型调用不能落盘(PaperAccount._load 缺文件只返默认 dict)。"""
    _portfolio_payload(_m("m_x"), tmp_path, request=None)
    assert not (tmp_path / "paper" / "model_m_x.json").exists()


def test_price_fallback_flagged_in_portfolio(tmp_path):
    '缺价标记必须透到 portfolio'
    m = _m("m_pf")
    _acc(tmp_path, "m_pf")
    p = _portfolio_payload(m, tmp_path, request=None)
    pos = p["positions"][0]
    assert pos["price_source"] == "cost_fallback" and pos["priced"] is False
    assert pos["pnl_pct"] == 0.0, "缺价时必然为 0 —— 正是要标记的原因"


def test_frontend_uses_kind_and_price_source():
    """守卫: 后端发了字段前端不用等于白发; 两端(移动+PC)都要处理。"""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "user_frontend" / "index.html").read_text(encoding="utf-8")
    assert src.count("portfolio.kind") >= 3, "组合/持仓文案未按 kind 泛化"
    assert "p.price_source === 'cost_fallback'" in src, "持仓网格未处理缺价"
    assert src.count("modelShownMetrics") >= 4, "策略页指标未改成实盘优先(两端都要)"
