"""RiskGateway 为模拟交易提供逐单风控。

每笔买卖先过风控规则, 拒单带明确原因(不出现黑盒拒单——原产品完成定义之一)。
拒单流水落 data/risk_rejections.jsonl, 后台可查(风控拒单流水页数据源)。
"""
from __future__ import annotations

import json
import logging
import math
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 流水使用北京时间。读取时也需要转换历史记录中的 UTC 时间。
_CN_TZ = timezone(timedelta(hours=8))


def _to_cn(ts: str) -> str:

    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    if dt.tzinfo is None:
        return ts
    return dt.astimezone(_CN_TZ).isoformat(timespec="seconds")
_lock = threading.Lock()

DEFAULT_RISK_RULES = {
    # 账户从峰值回撤到该阈值时停止开新仓。
    "max_account_drawdown_pct": 30.0,
    # 持仓低于该阈值时可恢复开仓，防止全现金账户被永久锁死。
    "drawdown_gate_exposure_floor_pct": 10.0,
    "max_positions": 8,
    "max_single_position_pct": 0.5,     # 单票不超总资产50%
    # 最低佣金给单笔买入带来的额外成本上限，单位为基点。
    "max_min_commission_drag_bp": 35.0,
}


class RiskGateway:
    def __init__(self, rules: dict[str, Any] | None = None) -> None:
        self.rules = {**DEFAULT_RISK_RULES, **(rules or {})}

    def evaluate_order(self, *, account: dict, positions: list[dict], order: dict) -> dict:
        side = str(order.get("side") or "").upper()
        code = str(order.get("code") or "").strip()
        qty = _f(order.get("qty", order.get("quantity")))
        price = _f(order.get("price"))
        amount = _f(order.get("amount"), qty * price)
        checks: list[dict] = []

        if side not in {"BUY", "SELL"}:
            checks.append(_reject("invalid_side", "方向必须是 BUY/SELL"))
        if not code:
            checks.append(_reject("missing_code", "缺少股票代码"))
        if qty <= 0 or price <= 0 or amount <= 0:
            checks.append(_reject("invalid_amount", "数量/价格/金额必须为正"))

        total = _f(account.get("total_asset"), _f(account.get("initial_cash")))
        init = _f(account.get("initial_cash"), total)
        cash = _f(account.get("available_cash"), _f(account.get("cash")))

        if side == "BUY":
            # 使用盯市权益高水位计算回撤，仓位充分下降后可解除开仓限制。
            invested = _invested_pct(total=total, cash=cash)
            floor = abs(_f(self.rules.get("drawdown_gate_exposure_floor_pct"), 10.0))
            peak = _peak_of(account, total=total, init=init)
            dd = (total - peak) / peak * 100.0 if peak > 0 else 0.0
            max_dd = abs(_f(self.rules.get("max_account_drawdown_pct"), 30.0))
            if dd <= -max_dd and invested >= floor:
                checks.append(_reject("account_drawdown_limit",
                                      f"距峰值{peak:.0f}回撤{dd:.2f}%超{-max_dd:.1f}%限制"
                                      f"且仓位{invested:.1f}%仍在{floor:.0f}%之上, "
                                      f"停止加仓(净值回到阈值内、或仓位降到"
                                      f"{floor:.0f}%以下自动恢复)"))
            # 回撤限制只适用于买单，卖单仍按各自的条件校验。
            maxp = int(max(1, _f(self.rules.get("max_positions"), 8)))
            held = {str(p.get("code") or "").strip() for p in positions if p.get("code")}
            if code not in held and len(held) >= maxp:
                checks.append(_reject("max_positions", f"持仓数将超上限{maxp}"))
            if amount > cash:
                checks.append(_reject("cash_limit", f"金额{amount:.0f}超可用资金{cash:.0f}"))
            single = max(0.01, min(_f(self.rules.get("max_single_position_pct"), 0.5), 1.0))


            existing = sum(_f(p.get("cost_amount")) for p in positions
                          if str(p.get("code") or "").strip() == code)
            if total > 0 and (existing + amount) > total * single:
                checks.append(_reject("single_position_limit",
                                      f"单票金额(已持{existing:.0f}+本笔{amount:.0f})"
                                      f"超总资产{single*100:.0f}%限制"))
            # —— 最小单笔守卫: 最低佣金不许成为成本主项 ————————————————————
            # 只判买单。卖单不判是刻意的: 拒绝卖出等于把碎片仓**永久困住**(它还得继续
            # 承担价格风险), 而碎片仓正是这道守卫要防止**产生**的东西 —— 治源不堵出口。
            from app.services.paper_account import min_commission_drag_bp
            drag = min_commission_drag_bp(amount)
            max_drag = abs(_f(self.rules.get("max_min_commission_drag_bp"), 35.0))
            if amount > 0 and drag > max_drag:
                checks.append(_reject(
                    "min_fee_drag",
                    f"单笔{amount:.0f}元的最低佣金摊薄成本{drag:.1f}bp超{max_drag:.0f}bp限制, "
                    f"不下单(成本吃掉收益)"))
        elif side == "SELL":
            held_qty = sum(_f(p.get("available_qty", p.get("qty")))
                           for p in positions if str(p.get("code") or "").strip() == code)
            if qty > held_qty:
                checks.append(_reject("position_quantity_limit",
                                      f"卖出{qty:.0f}超可卖{held_qty:.0f}(T+1冻结?)"))

        rejected = [c for c in checks if c["status"] == "rejected"]
        return {"status": "rejected" if rejected else "approved",
                "approved": not rejected,
                "reasons": [c["reason"] for c in rejected],
                "checks": checks, "rule_version": "v2"}


def _f(v, default: float = 0.0) -> float:
    '转 float, 转不了或不是有限数就回落 default'
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _invested_pct(*, total: float, cash: float) -> float:
    '当前投资比例 = (总资产 - 现金)/总资产 × 100'
    if total <= 0:
        return 100.0
    return max(0.0, min(100.0, (total - cash) / total * 100.0))


def _peak_of(account: dict, *, total: float, init: float) -> float:
    '本次判据用的权益峰值'
    p = _f(account.get("peak_asset"))
    return max(p, total) if p > 0 else max(init, total)


def _reject(code: str, reason: str) -> dict:
    return {"status": "rejected", "code": code, "reason": reason}


def rejected_codes(result: dict) -> set[str]:
    """本次拒单命中的规则码集合(调用方据此分桶统计, 别去匹配 reason 文案 —— 文案会变)。"""
    return {str(c.get("code") or "") for c in (result.get("checks") or [])
            if c.get("status") == "rejected"}


def slot_budget_headroom(per_slot_amount: float, rules: dict | None = None) -> dict:
    '"每仓预算"距最小单笔守卫还有多少余量'
    from app.services.paper_account import (
        COMMISSION_RATE,
        MIN_COMMISSION,
        min_commission_drag_bp,
    )
    limit = abs(_f((rules or {}).get("max_min_commission_drag_bp"),
                   _f(DEFAULT_RISK_RULES["max_min_commission_drag_bp"])))
    drag = min_commission_drag_bp(per_slot_amount)
    return {
        "per_slot": _f(per_slot_amount),
        "drag_bp": drag,
        "limit_bp": limit,
        "ok": drag <= limit,
        # 余量倍数(1.0 = 正好卡在门槛上); drag=0 表示这个档位根本不踩最低佣金
        "headroom_x": (limit / drag) if drag > 0 else float("inf"),
        "min_viable_per_slot": MIN_COMMISSION * 1e4 / (limit + COMMISSION_RATE * 1e4),
    }


def warn_if_slot_budget_starved(per_slot_amount: float, *, who: str,
                                rules: dict | None = None) -> dict:
    """`slot_budget_headroom` 的告警包装: 不 ok 就打一条**写明后果与修法**的 warning。

    调仓计算出本轮预算后调用。告警与换算结果供调用方展示。
    """
    h = slot_budget_headroom(per_slot_amount, rules)
    if not h["ok"]:
        logger.warning(
            "【配置自锁】%s 的每仓预算 %.0f 元 ⇒ 最低佣金摊薄 %.1fbp ≥ 上限 %.0fbp: "
            "该档位每一笔买单都会被最小单笔守卫拒绝(外部只表现为「没信号」)。"
            "修法: 每仓预算至少 %.0f 元(减少持仓只数或提高资金档), 或调高 "
            "max_min_commission_drag_bp(但那等于承认成本超回测建模的往返成本)。",
            who, h["per_slot"], h["drag_bp"], h["limit_bp"], h["min_viable_per_slot"])
    return h


def account_view(account, *, total_asset: float, fallback_initial: float) -> dict:
    """风控用的账户视图 —— 模型下单路径构造它的**唯一出口**。

    使用账户保存的初始资金，更新权益高水位并返回本次下单所用视图。
    """
    peak = account.observe_equity(total_asset)
    return {"total_asset": float(total_asset),
            "initial_cash": float(account.state.get("initial_cash") or fallback_initial),
            "cash": float(account.state.get("cash", 0) or 0),
            "peak_asset": peak}


def log_rejection(data_dir, account_id: str, order: dict, result: dict) -> None:
    """拒单流水落盘(后台风控页数据源)。"""
    try:
        p = Path(data_dir) / "risk_rejections.jsonl"
        rec = {"ts": datetime.now(_CN_TZ).isoformat(timespec="seconds"),
               "account": account_id, "side": order.get("side"), "code": order.get("code"),
               "qty": order.get("qty"), "price": order.get("price"),
               "reasons": result.get("reasons", [])}
        with _lock, p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug("风控拒单流水写入跳过: %s", e)


def read_rejections(data_dir, limit: int = 100, offset: int = 0,
                    account: str = "", q: str = "", date: str = "") -> dict:
    '拒单流水倒序分页'
    p = Path(data_dir) / "risk_rejections.jsonl"
    if not p.exists():
        return {"items": [], "total": 0}
    q = (q or "").strip().lower()
    rows = []
    for ln in reversed(p.read_text(encoding="utf-8").strip().splitlines()):
        try:
            r = json.loads(ln)
        except Exception:
            continue
        r["ts"] = _to_cn(str(r.get("ts", "")))     # 先归一, 再按日期筛
        if account and str(r.get("account") or "") != account:
            continue
        if date and not str(r.get("ts") or "").startswith(date):
            continue
        if q and q not in str(r.get("code") or "").lower():
            continue
        rows.append(r)
    return {"items": rows[offset:offset + limit], "total": len(rows)}
