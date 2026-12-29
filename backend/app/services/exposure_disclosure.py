"""模拟组合的名义预算和实际持仓披露。"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: `exposure` 闸值的语义标签 —— 它决定"本轮允许新开几只", 不是"账户里有多少仓位"。
NEW_OPEN_GATE = "new_open_gate"

_ROLE_CN = "名额限制不减已有持仓，只描述开仓预算，不代表实际持仓。"
_NOTE = "名义预算与账户实际持仓市值分别披露，缺价时标注来源。"

_BASIS_CN = {
    "as_executed": ("本轮调仓**实际使用**的口径 —— 几个数直接取自执行时算出的那几个变量"
                    "(预算基数/每仓预算/名额), 披露层不重算, 不存在第二套口径。"),
    "static": ("按**当前账户 + 当前闸值**静态推算 —— 本次调用没有执行任何交易, "
               "每仓预算按配置的名额计算。"),
}

_BASE_SOURCE_CN = {
    "initial_capital": "固定本金(position_sizing=equal, 预算基数不随盈亏变化)",
    "compound_equity": "当前净值 = 现金 + 持仓盯市(滚仓档 position_sizing=compound)",
}

_VALUATION_CN = {
    "market": "全部持仓都取到最新价, 盯市值可信",
    "cost_fallback": "部分持仓缺最新价, 已用成本价兜底(见 price_source_exceptions), "
                     "该部分市值是成本口径不是盯市口径",
    "incomplete": "有持仓既无最新价也无成本价 ⇒ 真实占比**不给近似值**(见 pct_reason)",
}


# ---------------------------------------------------------------------------
# 逐只盯市(带价格来源)
# ---------------------------------------------------------------------------

def cost_fallback_price(pos: dict) -> tuple[float, str]:
    '成本价兜底'
    try:
        cp = float(pos.get("cost_price") or 0)
    except (TypeError, ValueError):
        cp = 0.0
    if cp > 0:
        return cp, "cost_price"
    try:
        qty = int(pos.get("qty") or 0)
        amt = float(pos.get("cost_amount") or 0)
    except (TypeError, ValueError):
        return 0.0, ""
    if qty > 0 and amt > 0:
        return amt / qty, "cost_amount"
    return 0.0, ""


def mark_positions(positions: dict | None, prices: dict | None) -> dict:
    '持仓逐只盯市'
    rows: list[dict] = []
    mv = 0.0
    fallback: list[str] = []
    unpriced: list[str] = []
    for code, pos in sorted((positions or {}).items()):
        if not isinstance(pos, dict):
            continue
        try:
            qty = int(pos.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            continue
        try:
            px = float((prices or {}).get(code) or 0)
        except (TypeError, ValueError):
            px = 0.0
        src = "last"
        if px <= 0:
            px, why = cost_fallback_price(pos)
            src = f"cost:{why}" if px > 0 else "none"
        if src == "none":
            unpriced.append(code)
            rows.append({"code": code, "qty": qty, "price": None,
                         "price_source": "none", "market_value": None,
                         "note": "既无最新价也无成本价, 该只市值算不出来"})
            continue
        if src != "last":
            fallback.append(code)
            rows.append({"code": code, "qty": qty, "price": round(px, 4),
                         "price_source": src, "market_value": round(px * qty, 2),
                         "note": "缺最新价, 按成本价兜底(非盯市口径)"})
        else:
            rows.append({"code": code, "qty": qty, "price": round(px, 4),
                         "price_source": src, "market_value": round(px * qty, 2)})
        mv += px * qty
    return {"rows": rows, "market_value": round(mv, 2), "positions": len(rows),
            "priced": sum(1 for r in rows if r["price_source"] == "last"),
            "cost_fallback_codes": fallback, "unpriced_codes": unpriced}


# ---------------------------------------------------------------------------
# 预算基数(静态路径专用 —— 执行路径把自己算好的那个数递进来, 不走这里)
# ---------------------------------------------------------------------------

def budget_base_capital(sizing: str, cash: float, positions: dict | None,
                        prices: dict | None, initial_capital: float) -> tuple[float, str, str]:
    '预算基数'
    if str(sizing) == "compound":
        _mv = 0.0
        for _c, _p in (positions or {}).items():
            _px = float((prices or {}).get(_c) or 0) or cost_fallback_price(_p)[0]
            _mv += _px * int(_p.get("qty", 0))
        equity = float(cash) + _mv
        return max(equity, 1.0), "compound_equity", _compound_blind_spot(positions, prices)
    return float(initial_capital), "initial_capital", ""


def _compound_blind_spot(positions: dict | None, prices: dict | None) -> str:
    '滚仓档预算基数**兜底之后仍剩下的**盲区: 既无最新价, 也没有任何成本记录'
    blind: list[str] = []
    for code, pos in (positions or {}).items():
        if not isinstance(pos, dict):
            continue
        try:
            if int(pos.get("qty") or 0) <= 0:
                continue
            if float((prices or {}).get(code) or 0) > 0:
                continue
        except (TypeError, ValueError):
            continue
        if cost_fallback_price(pos)[0] > 0:
            continue
        blind.append(code)
    if not blind:
        return ""
    return (f"⚠️ 滚仓档预算基数按**执行侧口径**计算(与下单同源): {len(blind)} 只持仓"
            f"({', '.join(sorted(blind)[:5])})既无最新价, 账户记录里也没有任何成本"
            f"记录(cost_price / cost_amount 都取不到), 在该口径下按 0 计入净值 ⇒ "
            f"预算基数被低估、每仓预算随之偏小。本接口如实报出这个实况, "
            f"**不在披露层偷偷编一个价出来**(那会让状态与下单对不上)。")


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------

def build(*, exposure: float | None, in_rank: int | None, n_eff: int | None,
          slot_budget: float | None, base_capital: float,
          base_capital_source: str, positions: dict | None, prices: dict | None,
          basis: str, gate_status: str = "", exposure_reason: str = "",
          base_capital_caveat: str = "") -> dict:
    '把名义与真实拼成一份**两个数都如实**的披露体'
    base = float(base_capital or 0)
    out: dict = {
        "basis": basis,
        "basis_cn": _BASIS_CN.get(basis, ""),
        "base_capital": round(base, 2),
        "base_capital_source": base_capital_source,
        "base_capital_source_cn": _BASE_SOURCE_CN.get(base_capital_source, ""),
        "note": _NOTE,
    }
    if base_capital_caveat:
        out["base_capital_caveat"] = base_capital_caveat

    # ---- 名义: 闸值本身 + 它的真实语义 ----
    if exposure is None:
        out["nominal"] = {
            "available": False,
            "reason": exposure_reason or "未提供开仓比例，不兜底填值",
            "role": NEW_OPEN_GATE, "role_cn": _ROLE_CN,
            "exposure": None, "in_rank": in_rank, "n_eff": None,
            "slot_budget": None, "cap": None, "pct": None,
        }
    else:
        cap = float(n_eff or 0) * float(slot_budget or 0)
        out["nominal"] = {
            "available": True,
            "role": NEW_OPEN_GATE, "role_cn": _ROLE_CN,
            "exposure": round(float(exposure), 6),
            "in_rank": in_rank,
            "n_eff": n_eff,
            "slot_budget": round(float(slot_budget or 0), 2),
            "cap": round(cap, 2),
            "pct": round(cap / base, 6) if base > 0 else None,
            "gate_status": gate_status,
        }
        if gate_status and gate_status != "ready":


            out["nominal"]["gate_note"] = (
                f"⚠️ 闸值来自**兜底/最后可信状态**(nn_gate.data_status={gate_status}), "
                f"不是本轮用行情算出来的; 交易路径此刻用的确实是这个数。")
        if base <= 0:
            out["nominal"]["pct_reason"] = "预算基数 ≤ 0, 名义占比无从计算"

    # ---- 真实: 持仓 × 最新价, 现算 ----
    mk = mark_positions(positions, prices)
    valuation = ("incomplete" if mk["unpriced_codes"]
                 else "cost_fallback" if mk["cost_fallback_codes"] else "market")
    actual: dict = {
        "market_value": mk["market_value"],
        "positions": mk["positions"],
        "priced": mk["priced"],
        "cost_fallback": len(mk["cost_fallback_codes"]),
        "cost_fallback_codes": mk["cost_fallback_codes"],
        "unpriced": len(mk["unpriced_codes"]),
        "unpriced_codes": mk["unpriced_codes"],
        "valuation": valuation,
        "valuation_cn": _VALUATION_CN[valuation],
        # 只列**异常**的那几只(缺价/兜底): 正常持仓明细各查询面本来就有, 这里重复一遍
        # 只会把响应撑大; 而缺价那几只是"这个数为什么不可全信"的唯一归因线索。
        "price_source_exceptions": [r for r in mk["rows"] if r["price_source"] != "last"],
    }
    if mk["unpriced_codes"]:
        actual["pct"] = None
        actual["pct_reason"] = (
            f"{len(mk['unpriced_codes'])} 只持仓既无最新价也无成本价"
            f"({', '.join(mk['unpriced_codes'][:5])}), 真实占比**不给近似值** —— "
            f"给了会系统性低估, 而事后分辨不出来")
    elif base <= 0:
        actual["pct"] = None
        actual["pct_reason"] = "预算基数 ≤ 0, 真实占比无从计算"
    else:
        actual["pct"] = round(mk["market_value"] / base, 6)
    out["actual"] = actual


    n_pct = out["nominal"].get("pct")
    a_pct = actual.get("pct")
    if a_pct is None or n_pct is None:
        out["actual_over_nominal"] = None
        out["actual_over_nominal_reason"] = (
            "名义或真实占比有一个算不出来(见各自的 reason), 倍数不编")
    elif n_pct <= 0:
        out["actual_over_nominal"] = None
        out["actual_over_nominal_reason"] = (
            f"名义占比为 0(闸值 {out['nominal'].get('exposure')} 下 n_eff="
            f"{out['nominal'].get('n_eff')}, 本轮一个新仓都不许开), 除数为 0 不编倍数; "
            f"真实占比仍为 {a_pct:.2%} —— 这正是「闸只挡新开仓」的极端形态")
    else:
        out["actual_over_nominal"] = round(a_pct / n_pct, 4)
    return out


def build_for_model(model, *, state: dict | None, prices: dict | None,
                    exposure: float | None, exposure_reason: str = "",
                    gate_status: str = "") -> dict:
    '状态接口用的静态披露(没有一次真实执行可借, 按当前账户 + 当前闸值推算)'
    from app.services import nn_resolver
    from app.services.bar_nn_live import effective_slots

    positions = (state or {}).get("positions") or {}
    try:
        cash = float((state or {}).get("cash") or 0)
    except (TypeError, ValueError):
        cash = 0.0
    try:
        if nn_resolver.private_models_enabled():
            sp = nn_resolver.resolve_strategy_params(model, source=nn_resolver.current_source())
            in_rank = max(1, int(sp.in_rank))
            sizing = sp.position_sizing
        else:
            in_rank = model.genome.params.get("in_rank")
            if type(in_rank) is not int or in_rank <= 0:
                return {"available": False, "reason": "未提供每仓预算的名额数"}
            sizing = model.genome.position_sizing
    except Exception as e:                     # 畸形 genome / 未知解析口径
        logger.debug("暴露披露: 参数解析失败 %s: %s", getattr(model, "id", "?"), e)
        return {"available": False,
                "reason": f"调仓参数解析失败, 不猜也不兜底: {str(e)[:100]}"}
    base, source, caveat = budget_base_capital(
        sizing, cash, positions, prices, getattr(model, "initial_capital", 0.0))
    n_eff = None if exposure is None else effective_slots(in_rank, exposure)
    return {"available": True, **build(
        exposure=exposure, in_rank=in_rank, n_eff=n_eff,
        slot_budget=(base / in_rank) if in_rank else None,
        base_capital=base, base_capital_source=source,
        positions=positions, prices=prices, basis="static",
        gate_status=gate_status, exposure_reason=exposure_reason,
        base_capital_caveat=caveat)}
