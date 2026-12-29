'缺价回退必须可见'
from __future__ import annotations

from app.services.paper_account import PaperAccount


def _acc(tmp_path):
    a = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_p")
    a.buy("600000", 10.0, 1000)
    return a


def test_priced_position_marked_realtime(tmp_path):
    p = _acc(tmp_path).snapshot({"600000": 12.0})["positions"][0]
    assert p["price_source"] == "realtime" and p["priced"] is True
    assert p["pnl"] > 0, "有现价时盈亏必须是真实值"


def test_missing_price_is_flagged_not_silently_zero(tmp_path):
    """核心: 缺价时 pnl 恰好为 0, 必须有字段能把它和"真持平"区分开。"""
    p = _acc(tmp_path).snapshot({})["positions"][0]
    assert p["price_source"] == "cost_fallback" and p["priced"] is False
    assert p["pnl"] == 0.0, "回退成本价时 pnl 必然为 0 —— 这正是要标记的原因"


def test_real_flat_position_is_distinguishable(tmp_path):
    """真的持平(现价==成本)也是 pnl=0, 但 price_source 不同 —— 两者必须可分辨。"""
    acc = _acc(tmp_path)
    cost = acc.snapshot({})["positions"][0]["cost_price"]
    flat = acc.snapshot({"600000": cost})["positions"][0]
    assert flat["pnl"] == 0.0 or abs(flat["pnl"]) < 1
    assert flat["price_source"] == "realtime", "真持平必须标 realtime, 否则与缺价混淆"


def test_frontend_reads_the_field(tmp_path):
    """守卫: 后端发了字段但前端不用等于白发。两端都要按 cost_fallback 分支渲染。"""
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "user_frontend" / "index.html"
    src = p.read_text(encoding="utf-8")
    assert "cost_fallback" in src, "前端未按缺价状态区分渲染"
    assert src.count("cost_fallback") >= 2, "持仓行的来源标签与盈亏格都要处理"


def test_buy_rows_have_no_realized_pnl(tmp_path):
    """买入成交**天生没有**已实现盈亏 —— 前端不该把它显示成 0.00。"""
    acc = _acc(tmp_path)
    buy = acc.state["trades"][-1]
    assert buy["side"] == "BUY" and "realized_pnl" not in buy
    acc.mark_available("600000")
    acc.sell("600000", 12.0, 1000)
    sell = acc.state["trades"][-1]
    assert sell["side"] == "SELL" and sell["realized_pnl"] is not None


def test_frontend_shows_dash_for_buy_realized():
    """守卫: 两端(移动卡片 + PC表格)都要对买入显示「—」。"""
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "user_frontend" / "index.html"
    src = p.read_text(encoding="utf-8")
    assert src.count("deal.side === 'BUY'") >= 2, "买入的已实现盈亏未在两端都改成 —"
