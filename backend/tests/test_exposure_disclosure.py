from datetime import date

import pytest

from app.services import exposure_disclosure as xd
from app.services import market_state
from app.services.bar_nn_live import rebalance_to_targets
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel


_CAP = 160_000.0
_IN_RANK = 16
_N_HELD = 13


@pytest.fixture(autouse=True)
def _clear_shared_caches():

    def _clear():
        from app.services import market_breadth, model_runtime_view
        market_breadth._cache.clear()
        market_state.invalidate()
        model_runtime_view._reset_market_cache()
    _clear()
    yield
    _clear()


def _model(mid: str, cap: float = _CAP, in_rank: int | None = _IN_RANK,
           sizing: str = "equal") -> QuantModel:
    params = {"engine": "external_rebalance", "model_kind": "bar_nn_portfolio"}
    if in_rank is not None:
        params["in_rank"] = in_rank
    g = Genome(strategy_id="bar_nn_portfolio", params=params,
               holding_days=1, max_positions=16, max_exposure_pct=1.0)
    g.position_sizing = sizing
    return QuantModel(id=mid, name=f"暴露披露测试{mid}", source="nn", genome=g,
                      initial_capital=cap, status="running")


def _codes(n: int) -> list[str]:
    return [f"6000{i:02d}" for i in range(n)]


def _unlock(data_dir, model) -> PaperAccount:

    acc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                       account_id=f"model_{model.id}")
    for pos in acc.state["positions"].values():
        pos["available_qty"] = pos["qty"]
    acc._save()
    return acc


def test_weak_market_reports_both_numbers_truthfully(tmp_path):

    m = _model("m_xd_weak")
    codes = _codes(_N_HELD)
    prices = {c: 10.0 for c in codes}
    tg = [{"code": c} for c in codes]
    d0 = date.today().isoformat()

    r1 = rebalance_to_targets(tmp_path, m, tg, prices, d0, exposure=1.0, prev_closes=prices)
    assert r1["bought"] == _N_HELD, f"前提没成立, 未达到预定数量: {r1['skips']}"

    _unlock(tmp_path, m)
    d1 = date.today().isoformat()
    r2 = rebalance_to_targets(tmp_path, m, tg, prices, d1, exposure=0.25, prev_closes=prices)
    assert r2["sold"] == 0 and r2["bought"] == 0, \
        "降仓当天不该有成交(既有行为), 场景前提被破坏了"

    d = r2["exposure_disclosure"]
    assert d["available"] is True and d["basis"] == "as_executed"
    n, a = d["nominal"], d["actual"]


    assert n["available"] is True
    assert n["exposure"] == 0.25
    assert n["role"] == xd.NEW_OPEN_GATE
    assert "不减已有持仓" in n["role_cn"], "没写清 exposure 只挡新开仓 = 数字还是会被误读"
    assert n["in_rank"] == _IN_RANK and n["n_eff"] == 4
    assert n["slot_budget"] == 10_000.0 and n["cap"] == 40_000.0
    assert n["pct"] == 0.25


    assert a["positions"] == _N_HELD and a["priced"] == _N_HELD
    assert a["market_value"] == 130_000.0
    assert a["pct"] == pytest.approx(0.8125, abs=1e-6)
    assert a["valuation"] == "market"


    assert a["pct"] > n["pct"] * 3, \
        f"真实占比没有显著高于名义, 场景失效: 名义{n['pct']} 真实{a['pct']}"
    assert d["actual_over_nominal"] == pytest.approx(3.25, abs=1e-3), \
        f"倍数不对: {d['actual_over_nominal']}"
    assert d["base_capital"] == _CAP and d["base_capital_source"] == "initial_capital"


def test_no_positions_reports_actual_zero_not_the_gate_value(tmp_path):

    m = _model("m_xd_empty")
    r = rebalance_to_targets(tmp_path, m, [], {}, date.today().isoformat(),
                             exposure=0.25)
    d = r["exposure_disclosure"]
    a, n = d["actual"], d["nominal"]
    assert a["positions"] == 0 and a["market_value"] == 0.0
    assert a["pct"] == 0.0, f"空仓却报出非零真实占比: {a}"
    assert a["unpriced"] == 0 and a["cost_fallback"] == 0

    assert n["exposure"] == 0.25 and n["available"] is True
    assert d["actual_over_nominal"] == 0.0


def test_missing_price_falls_back_to_cost_with_an_explicit_source_mark():

    positions = {
        "600000": {"qty": 1000, "cost_amount": 9_000.0},
        "600001": {"qty": 1000, "cost_amount": 8_000.0},
    }
    d = xd.build(exposure=0.25, in_rank=12, n_eff=3, slot_budget=10_000.0,
                 base_capital=300_000.0, base_capital_source="initial_capital",
                 positions=positions, prices={"600000": 10.0}, basis="static")
    a = d["actual"]
    assert a["valuation"] == "cost_fallback"
    assert "成本价兜底" in a["valuation_cn"]
    assert a["cost_fallback_codes"] == ["600001"] and a["priced"] == 1
    marks = {r["code"]: r["price_source"] for r in a["price_source_exceptions"]}
    assert marks == {"600001": "cost:cost_amount"}, \
        f"兜底来源没有逐只标记出来: {a['price_source_exceptions']}"

    assert a["market_value"] == 18_000.0
    assert a["pct"] == pytest.approx(0.06, abs=1e-9)


def test_totally_unpriceable_position_makes_pct_null_not_a_quiet_understatement():

    positions = {
        "600000": {"qty": 1000, "cost_amount": 9_000.0},
        "600002": {"qty": 500, "cost_amount": 0.0},
    }
    d = xd.build(exposure=0.25, in_rank=12, n_eff=3, slot_budget=10_000.0,
                 base_capital=300_000.0, base_capital_source="initial_capital",
                 positions=positions, prices={"600000": 10.0}, basis="static")
    a = d["actual"]
    assert a["valuation"] == "incomplete"
    assert a["unpriced_codes"] == ["600002"]
    assert a["pct"] is None, f"估不出来却给了个数: {a['pct']}"
    assert "不给近似值" in a["pct_reason"] and "600002" in a["pct_reason"]

    assert d["actual_over_nominal"] is None and d["actual_over_nominal_reason"]

    assert a["market_value"] == 10_000.0


def test_gate_unavailable_does_not_fall_back_to_1_or_0_2():

    d = xd.build(exposure=None, in_rank=30, n_eff=None, slot_budget=None,
                 base_capital=300_000.0, base_capital_source="initial_capital",
                 positions={"600000": {"qty": 1000, "cost_amount": 9_000.0}},
                 prices={"600000": 10.0}, basis="static",
                 exposure_reason="趋势择时闸值取不到(data_status=error), 不兜底")
    n = d["nominal"]
    assert n["available"] is False and n["exposure"] is None and n["pct"] is None
    assert "不兜底" in n["reason"]

    assert d["actual"]["pct"] == pytest.approx(10_000.0 / 300_000.0, abs=1e-6)
    assert d["actual_over_nominal"] is None


def test_static_base_capital_matches_the_executed_one(tmp_path):

    m = _model("m_xd_compound", cap=100_000.0, in_rank=5, sizing="compound")
    codes = _codes(5)
    prices = {c: 10.0 for c in codes}
    tg = [{"code": c} for c in codes]
    rebalance_to_targets(tmp_path, m, tg, prices, date.today().isoformat(),
                         exposure=1.0)
    acc = _unlock(tmp_path, m)


    cash_before = float(acc.state.get("cash", 0))
    pos_before = {c: dict(p) for c, p in acc.state.get("positions", {}).items()}
    want, source, caveat = xd.budget_base_capital(
        "compound", cash_before, pos_before, prices, m.initial_capital)
    assert source == "compound_equity" and caveat == ""

    d1 = date.today().isoformat()
    r = rebalance_to_targets(tmp_path, m, tg, prices, d1, exposure=1.0)
    got = r["exposure_disclosure"]["base_capital"]
    assert got == round(want, 2), (
        f"静态口径与执行口径分裂了: 执行侧 {got} vs 静态 {round(want, 2)}")
    assert r["exposure_disclosure"]["base_capital_source"] == "compound_equity"


def test_static_and_executed_agree_on_the_missing_price_fallback(tmp_path):

    m = _model("m_xd_cmp_nopx", cap=100_000.0, in_rank=5, sizing="compound")
    codes = _codes(5)
    rebalance_to_targets(tmp_path, m, [{"code": c} for c in codes],
                         {c: 10.0 for c in codes}, date.today().isoformat(),
                         exposure=1.0, prev_closes={c: 10.0 for c in codes})
    acc = _unlock(tmp_path, m)

    prices2 = {c: 10.0 for c in codes[1:]}
    cash_before = float(acc.state.get("cash", 0))
    pos_before = {c: dict(p) for c, p in acc.state.get("positions", {}).items()}
    want, source, caveat = xd.budget_base_capital(
        "compound", cash_before, pos_before, prices2, m.initial_capital)
    assert source == "compound_equity"
    assert caveat == "", f"cost_amount 兜得住的不该报盲区: {caveat!r}"

    d1 = date.today().isoformat()
    r = rebalance_to_targets(tmp_path, m, [{"code": c} for c in codes], prices2, d1,
                             exposure=1.0, prev_closes=prices2)
    got = r["exposure_disclosure"]["base_capital"]
    assert got == round(want, 2), (
        f"缺价分支上静态口径与执行口径分裂了: 执行侧 {got} vs 静态 {round(want, 2)}")

    zeroed = round(cash_before + sum(
        10.0 * int(p["qty"]) for c, p in pos_before.items() if c != codes[0]), 2)
    assert got > zeroed, f"缺价那只没被兜底计入, 场景失效: {got} vs 按0算 {zeroed}"


def test_compound_base_capital_counts_missing_price_positions_at_cost():

    positions = {"600000": {"qty": 1000, "cost_amount": 9_000.0}}
    base, source, caveat = xd.budget_base_capital(
        "compound", 5_000.0, positions, {}, 100_000.0)
    assert source == "compound_equity"
    assert base == 14_000.0, \
        f"缺价持仓没按成本价(9,000)计入预算基数, 又退回按 0 算了: {base}"
    assert caveat == "", f"能兜住的不该报盲区(告警会退化成噪音): {caveat!r}"

    ok_positions = {"600000": {"qty": 1000, "cost_price": 9.0, "cost_amount": 9_000.0}}
    base2, _s2, caveat2 = xd.budget_base_capital(
        "compound", 5_000.0, ok_positions, {}, 100_000.0)
    assert base2 == 14_000.0 and caveat2 == ""


def test_compound_blind_spot_is_disclosed_not_silently_papered_over():

    positions = {"600000": {"qty": 1000, "cost_amount": 0.0}}
    base, source, caveat = xd.budget_base_capital(
        "compound", 5_000.0, positions, {}, 100_000.0)
    assert source == "compound_equity"
    assert base == 5_000.0, "既无价也无成本, 该只本来就只能按 0 计入"
    assert caveat and "600000" in caveat and "cost_amount" in caveat, \
        f"盲区没有被说破: {caveat!r}"


def test_state_surface_exposes_both_numbers_per_model(tmp_path, monkeypatch):

    from app.services import model_runtime_view

    m = _model("m_xd_state")
    codes = _codes(_N_HELD)
    prices = {c: 10.0 for c in codes}
    rebalance_to_targets(tmp_path, m, [{"code": c} for c in codes], prices,
                         date.today().isoformat(), exposure=1.0, prev_closes=prices)

    monkeypatch.setattr(market_state, "get_state", lambda *a, **k: {
        "nn_gate": {"data_status": "insufficient", "exposure": 0.25}})
    out = model_runtime_view.build(tmp_path, [m], repo=None,
                                   last_prices_fn=lambda cs: {c: 10.0 for c in cs})
    cell = out["models"][0]["exposure_disclosure"]
    assert cell["available"] is True and cell["basis"] == "static"


    n = cell["nominal"]
    assert n["available"] is True and n["exposure"] == 0.25
    assert n["gate_status"] == "insufficient"
    assert "兜底" in n.get("gate_note", ""), f"兜底闸值没有被标注来源: {n}"
    assert n["n_eff"] == 4 and n["pct"] == 0.25

    assert cell["actual"]["market_value"] == 130_000.0
    assert cell["actual"]["pct"] == pytest.approx(0.8125, abs=1e-6)
    assert "不减已有持仓" in out["exposure_caliber"], \
        "顶层口径说明没写清 nn_gate.exposure 不是仓位 —— 数字还是会被误读"


def test_state_surface_says_not_applicable_for_non_nn_models(tmp_path):

    from app.services import model_runtime_view

    plain = QuantModel(id="m_xd_plain", name="普通", source="evolution",
                       genome=Genome(strategy_id="news_driven", params={},
                                     holding_days=3, max_positions=5),
                       initial_capital=100_000.0, status="running")
    out = model_runtime_view.build(tmp_path, [plain], repo=None, last_prices_fn=None)
    cell = out["models"][0]["exposure_disclosure"]
    assert cell["available"] is False and "非 NN 组合" in cell["reason"]


def test_disclosure_is_read_only(tmp_path):

    m = _model("m_xd_ro", cap=30_000.0, in_rank=3)
    codes = _codes(3)
    prices = {c: 10.0 for c in codes}
    r = rebalance_to_targets(tmp_path, m, [{"code": c} for c in codes], prices,
                             date.today().isoformat(), exposure=0.25, prev_closes=prices)
    acc = PaperAccount(tmp_path, initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    assert r["bought"] == 1 and r["skips"].get("降仓只数上限") == 2
    (code, pos), = acc.state["positions"].items()
    assert int(pos["qty"]) * prices[code] == 10_000.0, "每仓预算被披露改动了"
    d = r["exposure_disclosure"]
    assert d["nominal"]["n_eff"] == 1 and d["actual"]["market_value"] == 10_000.0
