'模型自我复盘(队列#11, reflection思想轻量重实现)'
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def _closed_trades(actions: list[dict]) -> list[dict]:
    """从动作记录配对买卖成已平仓交易。actions 时间正序。"""
    open_pos: dict[str, dict] = {}
    closed = []
    for a in actions:
        code, side = a.get("code"), a.get("side")
        if side == "BUY":
            open_pos[code] = a
        elif side == "SELL" and code in open_pos:
            b = open_pos.pop(code)
            bp, sp = float(b.get("price", 0)), float(a.get("price", 0))
            if bp > 0:
                closed.append({"code": code, "name": a.get("name", ""),
                               "buy_date": b.get("date"), "sell_date": a.get("date"),
                               "buy_price": bp, "sell_price": sp,
                               "pnl_pct": round((sp / bp - 1) * 100, 2),
                               "buy_reason": b.get("reason", ""), "sell_reason": a.get("reason", "")})
    return closed


def reflect(data_dir, model_id: str, model_name: str = "") -> dict:
    """对模型近期交割做复盘, 生成教训并落盘。"""
    from app.services.model_runner import recent_actions
    actions = list(reversed(recent_actions(data_dir, model_id, 200)))  # 正序


    try:
        from app.services.paper_account import PaperAccount
        from app.services.trade_reversal import excluded_trade_ids
        _acc = PaperAccount(data_dir, account_id=f"model_{model_id}")
        _excluded = excluded_trade_ids(_acc.state.get("trades", []) or [])
        if _excluded:
            actions = [a for a in actions if str(a.get("action_id") or "") not in _excluded]
    except Exception:
        logger.warning("模型复盘排除冲正配对失败(不阻断复盘, 按未排除处理)", exc_info=True)
    closed = _closed_trades(actions)
    if not closed:
        return {"model_id": model_id, "trades": 0, "note": "暂无已平仓交易可复盘"}
    wins = [t for t in closed if t["pnl_pct"] > 0]
    losses = [t for t in closed if t["pnl_pct"] <= 0]
    win_rate = round(len(wins) / len(closed) * 100, 1)
    avg_pnl = round(sum(t["pnl_pct"] for t in closed) / len(closed), 2)
    # 教训: 亏损集中在哪类买入理由
    loss_reasons = Counter(t["buy_reason"][:20] for t in losses)
    lessons = []
    if losses:
        worst = min(losses, key=lambda t: t["pnl_pct"])
        lessons.append(f"最大亏损 {worst['code']} {worst['pnl_pct']}%(买入理由:{worst['buy_reason']})")
    if loss_reasons:
        top_loss = loss_reasons.most_common(1)[0]
        lessons.append(f"亏损最集中的信号类型: 「{top_loss[0]}」({top_loss[1]}笔)")
    if win_rate < 45:
        lessons.append(f"胜率{win_rate}%偏低, 该策略在近期市况下需谨慎或调参")
    rec = {"ts": datetime.now(UTC).isoformat(timespec="seconds"),
           "model_id": model_id, "model_name": model_name,
           "trades": len(closed), "wins": len(wins), "losses": len(losses),
           "win_rate": win_rate, "avg_pnl_pct": avg_pnl, "lessons": lessons,
           "worst_trades": sorted(losses, key=lambda t: t["pnl_pct"])[:5]}
    try:
        p = Path(data_dir) / "reflections"
        p.mkdir(parents=True, exist_ok=True)
        with (p / f"{model_id}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug("反思记录保存跳过: %s", e)
    return rec


def read_reflections(data_dir, model_id: str, limit: int = 20) -> list[dict]:
    p = Path(data_dir) / "reflections" / f"{model_id}.jsonl"
    if not p.exists():
        return []
    out = []
    for ln in reversed(p.read_text(encoding="utf-8").strip().splitlines()):
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out
