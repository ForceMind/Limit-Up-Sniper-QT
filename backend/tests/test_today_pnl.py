'今日盈亏(交易页「模型交易」列表新增列)'
from __future__ import annotations

import re
from pathlib import Path

from app.services import equity_snapshot as es
from app.services.paper_account import PaperAccount

TSX = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Trading.tsx"


def _panel_src() -> str:
    '只取 `ModelAccountsPanel` 这一个组件的源码'
    src = TSX.read_text(encoding="utf-8")
    body = src[src.index("function ModelAccountsPanel"):]
    ends = [i for i in (body.find("\nfunction ", 1), body.find("\nexport function ", 1))
            if i > 0]
    return body[:min(ends)] if ends else body


def _snap(tmp_path, acc_id, date, *, cash, mv, missing=0):
    es.record(tmp_path, acc_id, cash=cash, market_value=mv, initial=100_000.0,
              as_of=date, priced=1 if not missing else 0, missing=missing)


def test_baseline_is_previous_day_not_last_row(tmp_path):

    _snap(tmp_path, "model_a", "2026-08-18", cash=50_000, mv=55_000)
    _snap(tmp_path, "model_a", "2026-08-19", cash=50_000, mv=58_000)

    got = es.today_pnl(tmp_path, "model_a", total_asset=108_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl_base_date"] == "2026-08-18", "基线必须是上一交易日"
    assert got["today_pnl"] == 3_000.0, "108000 − 105000; 取到今天那条会得到 0"
    assert got["today_pnl_status"] == es.TODAY_PNL_OK


def test_previous_close_skips_future_dates(tmp_path):
    """补算历史某天时, 不能把那天之后的快照当基线。"""
    for d, mv in (("2026-08-17", 10_000), ("2026-08-18", 20_000), ("2026-08-19", 30_000)):
        _snap(tmp_path, "model_b", d, cash=0, mv=mv)
    assert es.previous_close(tmp_path, "model_b", "2026-08-19")["date"] == "2026-08-18"
    assert es.previous_close(tmp_path, "model_b", "2026-08-18")["date"] == "2026-08-17"
    assert es.previous_close(tmp_path, "model_b", "2026-08-17") is None


def test_no_baseline_returns_none_not_zero(tmp_path):
    '全新模型(如 buy_gate=rising 至今未建仓)没有任何快照 → 必须是 None'
    got = es.today_pnl(tmp_path, "model_never_traded", total_asset=10_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl"] is None and got["today_pnl_pct"] is None
    assert got["today_pnl_status"] == es.TODAY_PNL_NO_BASELINE
    assert got["today_pnl_base_date"] is None


def test_unpriced_today_returns_none_not_a_fake_number(tmp_path):
    """今日有持仓取不到价 → total_asset 已回退成本价, 算出来的差值不可信。"""
    _snap(tmp_path, "model_c", "2026-08-18", cash=0, mv=100_000)
    got = es.today_pnl(tmp_path, "model_c", total_asset=100_000.0,
                       all_priced=False, today="2026-08-19")
    assert got["today_pnl"] is None
    assert got["today_pnl_status"] == es.TODAY_PNL_UNPRICED
    assert got["today_pnl_base_date"] == "2026-08-18", "状态不 ok 也要说清基线是哪天"


def test_zero_baseline_is_treated_as_no_baseline(tmp_path):
    """坏快照(权益 0)不能当分母/减数 —— 会算出一个看着像真的的垃圾数。"""
    _snap(tmp_path, "model_d", "2026-08-18", cash=0, mv=0)
    got = es.today_pnl(tmp_path, "model_d", total_asset=9_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl"] is None
    assert got["today_pnl_status"] == es.TODAY_PNL_NO_BASELINE


def test_cost_fallback_baseline_gives_number_but_flags_it(tmp_path):
    """基线那天缺过价: 数字照给(总比没有强), 但必须带标记, 前端打角标。"""
    _snap(tmp_path, "model_e", "2026-08-18", cash=0, mv=100_000, missing=2)
    assert es.load(tmp_path, "model_e")[-1]["valuation"] == "cost_fallback"
    got = es.today_pnl(tmp_path, "model_e", total_asset=101_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl"] == 1_000.0
    assert got["today_pnl_status"] == es.TODAY_PNL_COST_FALLBACK_BASELINE


def test_pct_denominator_is_previous_close_not_initial_capital(tmp_path):
    '百分比分母是**昨收总资产**(日收益率), 不是初始资金'
    es.record(tmp_path, "model_f", cash=0, market_value=200_000, initial=100_000.0,
              as_of="2026-08-18")
    got = es.today_pnl(tmp_path, "model_f", total_asset=202_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl"] == 2_000.0
    assert got["today_pnl_pct"] == 1.0, "2000/200000; 用初始资金当分母会得到 2.0"


def test_empty_position_account_is_priced_by_definition(tmp_path):
    """空仓账户没有东西要取价, all_priced=True 是对的, 不该退化成 unpriced。"""
    _snap(tmp_path, "model_g", "2026-08-18", cash=100_000, mv=0)
    got = es.today_pnl(tmp_path, "model_g", total_asset=100_000.0,
                       all_priced=True, today="2026-08-19")
    assert got["today_pnl"] == 0.0, "真的持平就该显示 0 —— 与'没有基线'必须能分辨"
    assert got["today_pnl_status"] == es.TODAY_PNL_OK


def test_wired_through_real_paper_account(tmp_path):
    """用真 PaperAccount 的 snapshot 走一遍: 字段名/取值路径都对得上。

    黄金母本式的自算自传会绕过接线 —— 这里必须从账户对象出发。
    """
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_h")
    acc.buy("600000", 10.0, 1000, name="浦发", as_of="2026-08-18", allow_history=True)
    _snap(tmp_path, "model_h", "2026-08-18", cash=acc.state["cash"], mv=10_000)

    snap = acc.snapshot({"600000": 11.0})
    poss = snap["positions"]
    got = es.today_pnl(tmp_path, "model_h", total_asset=snap["total_asset"],
                       all_priced=all(p["priced"] for p in poss), today="2026-08-19")
    assert got["today_pnl_status"] == es.TODAY_PNL_OK
    assert got["today_pnl"] > 0, "持仓从 10 涨到 11, 今日盈亏必须为正"


    snap2 = acc.snapshot({})
    got2 = es.today_pnl(tmp_path, "model_h", total_asset=snap2["total_asset"],
                        all_priced=all(p["priced"] for p in snap2["positions"]),
                        today="2026-08-19")
    assert got2["today_pnl_status"] == es.TODAY_PNL_UNPRICED
    assert got2["today_pnl"] is None


def test_accounts_endpoint_emits_the_four_fields():
    '`/api/models/accounts` 必须把四个字段都发出去'
    import ast
    src = Path(__file__).resolve().parents[1] / "app" / "api" / "models.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "model_accounts")
    calls = [n for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "today_pnl"]
    assert calls, "model_accounts 必须调用 equity_snapshot.today_pnl"
    starred = [n for n in ast.walk(fn) if isinstance(n, ast.Dict) and None in n.keys]
    assert starred, "today_pnl 的结果必须 ** 展开进返回 item"


def test_account_table_header_columns_and_colspan():
    '账户表的列数是活棘轮; 跨列行(若有)的 colSpan 必须等于列数'
    panel = _panel_src()
    n_th = panel.count("<th ")
    colspans = {int(s) for s in re.findall(r"colSpan=\{(\d+)\}", panel)}
    assert "今日盈亏" in panel, "账户表必须有「今日盈亏」列"
    assert n_th == 10, f"表头应有 10 列, 实际 {n_th}"
    assert not colspans or colspans == {n_th}, f"colSpan {colspans} 与表头列数 {n_th} 不一致"


def test_today_pnl_column_never_renders_zero_for_missing_data():
    """前端必须按 `today_pnl == null` 显示「—」, 不许 `?? 0` 兜底成 0。"""
    src = TSX.read_text(encoding="utf-8")
    assert "m.today_pnl == null" in src, "必须显式判 null 走「—」分支"
    assert "m.today_pnl ?? 0" not in src, "?? 0 会把'没有基线'伪装成'今天持平'"
