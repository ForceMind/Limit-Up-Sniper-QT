from __future__ import annotations

import json
import logging
from datetime import date as _date
from pathlib import Path

logger = logging.getLogger(__name__)


def compute(data_dir, model, last_prices: dict[str, float] | None = None) -> dict:

    out = {"has_live": False, "total_return": 0.0, "total_pnl": 0.0, "realized_pnl": 0.0,
           "win_rate": 0.0, "n_trades": 0, "n_orders": 0, "today_trades": 0,
           "max_drawdown": 0.0, "positions": 0, "total_asset": 0.0,
           "first_trade": "", "last_trade": ""}
    try:
        p = Path(data_dir) / "paper" / f"model_{model.id}.json"
        if not p.exists():
            return out
        st = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug("实盘指标读账户失败 %s: %s", model.id, e)
        return out

    trades = st.get("trades") or []
    positions = st.get("positions") or {}
    cash = float(st.get("cash") or 0)
    init = float(st.get("initial_cash") or model.initial_capital or 1)
    lp = last_prices or {}

    mv = 0.0
    missing: list[str] = []
    for code, pos in positions.items():
        qty = int(pos.get("qty") or 0)
        px = lp.get(code)
        if not px:      # 缺实时价 → 用成本价(保守, 不虚增收益)
            ca = float(pos.get("cost_amount") or 0)
            px = ca / qty if qty else 0
            if qty:
                missing.append(code)
        mv += qty * float(px)
    total = cash + mv


    from app.services.trade_reversal import excluded_trade_ids
    _excluded = excluded_trade_ids(trades)
    closed = [t for t in trades if t.get("side") == "SELL" and t.get("realized_pnl") is not None
              and str(t.get("source_action_id") or "") not in _excluded]
    wins = sum(1 for t in closed if float(t.get("realized_pnl") or 0) > 0)
    realized = sum(float(t.get("realized_pnl") or 0) for t in closed)

    # 权益曲线(按交割日): 起点=初始资金, 逐日累加当日已实现盈亏 → 算回撤
    by_day: dict[str, float] = {}
    for t in closed:
        by_day[str(t.get("date", ""))] = by_day.get(str(t.get("date", "")), 0.0) \
            + float(t.get("realized_pnl") or 0)
    # 回撤优先用**真实逐日盯市权益快照**(equity_snapshot, 盘后落盘)。
    # 没有快照时(新账户/快照未建)回退到"已实现盈亏阶梯 + 当前盯市点"的旧口径 ——
    # 旧口径的问题是中间那段浮亏起伏完全没记录, 持仓腰斩也可能显示回撤 0。
    mdd_source = "equity_curve"
    try:
        from app.services.equity_snapshot import drawdown as _dd
        from app.services.equity_snapshot import load as _load_eq
        eq_rows = _load_eq(data_dir, f"model_{model.id}")
    except Exception:
        eq_rows = []
    if eq_rows:
        mdd = _dd(eq_rows, current_total=total)
    else:
        mdd_source = "realized_only"
        eq, peak, mdd = init, init, 0.0
        for d in sorted(by_day):
            eq += by_day[d]
            peak = max(peak, eq)
            if peak > 0:
                mdd = max(mdd, (peak - eq) / peak)
        peak = max(peak, total)      # 当前盯市点(否则未平仓浮亏完全不进回撤)
        if peak > 0:
            mdd = max(mdd, (peak - total) / peak)

    dates = sorted({str(t.get("date", "")) for t in trades if t.get("date")})


    _today = _date.today().isoformat()
    out.update({
        "has_live": bool(trades),
        "total_return": round(total / init - 1, 6) if init else 0.0,
        "total_pnl": round(total - init, 2),
        "realized_pnl": round(realized, 2),
        "win_rate": round(wins / len(closed), 4) if closed else 0.0,
        "n_trades": len(closed),
        "n_orders": len(trades),
        "today_trades": sum(1 for t in trades if str(t.get("date", ""))[:10] == _today),
        "max_drawdown": round(mdd, 6),
        "positions": len(positions),
        "total_asset": round(total, 2),
        "first_trade": dates[0] if dates else "",
        "last_trade": dates[-1] if dates else "",
        # 估值可信度: priced=持仓全部拿到最新价; cost_fallback=部分按成本价顶替
        # (收益/回撤都会偏保守)。前端据此标注, 不把成本价当准确市值静默展示。
        "valuation_status": "cost_fallback" if missing else "priced",
        "missing_prices": missing[:20],
        # 回撤是按真实权益曲线还是按已实现盈亏的近似 —— 别让两者看起来一样可信
        "drawdown_source": mdd_source,
        "equity_days": len(eq_rows),
    })
    return out
