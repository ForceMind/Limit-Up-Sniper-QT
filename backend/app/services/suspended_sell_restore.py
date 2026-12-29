"""Apply explicitly reviewed local corrections to paper accounts."""
from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime

logger = logging.getLogger(__name__)

#: 金额比对容差(元)。账本里的金额都已 round 到分, 1 分以内视为一致。
_MONEY_TOL = 0.011

#: 冲正记录的幂等键前缀 —— `restore_<原SELL的source_action_id>`。
#: 执行前按它查重: 已存在 ⇒ 这个账户这一笔已经冲正过, 跳过(可重复调用)。
_RESTORE_PREFIX = "restore_"


@dataclass(frozen=True)
class _Expected:


    account_id: str
    code: str
    sell_action_id: str
    qty: int
    cost_amount: float
    entry_date: str
    cash_back: float


_WARN_CONCURRENCY = "冲正前须暂停并发写入，并备份本地模拟账本。"


def _read_plan(data_dir) -> list[_Expected]:
    file = Path(data_dir) / "imports" / "paper_corrections.json"
    if not file.exists():
        raise ValueError("未配置本地模拟账本冲正计划")
    entries = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("冲正计划应为非空数组")
    result = []
    seen = set()
    for row in entries:
        try:
            e = _Expected(**row)
            datetime.strptime(e.entry_date, "%Y-%m-%d")
            valid = (
                re.fullmatch(r"[A-Za-z0-9_-]{1,120}", e.account_id)
                and re.fullmatch(r"[0-9]{6}(?:[.](?:SH|SZ|BJ))?", e.code)
                and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", e.sell_action_id)
                and type(e.qty) is int and e.qty > 0
                and all(type(x) in (int, float) and math.isfinite(x) and x > 0
                        for x in (e.cost_amount, e.cash_back))
            )
        except (ValueError, OverflowError, TypeError) as err:
            raise ValueError("无效的冲正计划条目") from err
        if not valid or (e.account_id, e.sell_action_id) in seen:
            raise ValueError("无效或重复的冲正计划条目")
        seen.add((e.account_id, e.sell_action_id))
        result.append(e)
    return result


def _entry_date_from_trades(trades: list[dict], code: str, upto: int) -> str:
    '回放本账户流水, 求出 `upto` 这笔卖出之前该持仓的建仓日'
    qty = 0
    entry = ""
    for t in trades[:upto]:
        if str(t.get("code")) != code:
            continue
        n = int(t.get("qty") or 0)
        if str(t.get("side")) == "BUY":
            if qty <= 0:
                entry = str(t.get("date") or "")
            qty += n
        else:
            qty -= n
            if qty <= 0:
                qty, entry = 0, ""
    return entry


def _derive(acc_state: dict, exp: _Expected) -> tuple[dict | None, str]:
    '从账户自己的流水推出这一笔的冲正参数, 并与期望值交叉校验'
    trades: list[dict] = list(acc_state.get("trades") or [])
    restore_id = _RESTORE_PREFIX + exp.sell_action_id
    if any(str(t.get("source_action_id")) == restore_id for t in trades):
        return None, f"已冲正(存在 {restore_id}), 跳过"

    idx = [i for i, t in enumerate(trades)
           if str(t.get("source_action_id")) == exp.sell_action_id
           and str(t.get("side")) == "SELL" and str(t.get("code")) == exp.code]
    if not idx:
        return None, f"找不到原始 SELL 记录(source_action_id={exp.sell_action_id})"
    if len(idx) > 1:
        return None, f"原始 SELL 记录不唯一({len(idx)} 条), 需人工确认"
    i = idx[0]
    sell = trades[i]

    qty = int(sell.get("qty") or 0)
    amount = float(sell.get("amount") or 0.0)
    fee = float(sell.get("fee") or 0.0)
    pnl = sell.get("realized_pnl")
    if pnl is None:
        return None, "原始 SELL 记录缺 realized_pnl, 无法反推建仓成本"
    cash_back = round(amount - fee, 2)
    cost_amount = round(amount - fee - float(pnl), 2)
    entry_date = _entry_date_from_trades(trades, exp.code, i)


    if qty != exp.qty:
        return None, f"数量对不上: 账本 {qty} vs 期望 {exp.qty}"
    if abs(cash_back - exp.cash_back) > _MONEY_TOL:
        return None, f"应扣回现金对不上: 账本 {cash_back:.2f} vs 期望 {exp.cash_back:.2f}"
    if abs(cost_amount - exp.cost_amount) > _MONEY_TOL:
        return None, f"建仓成本对不上: 账本 {cost_amount:.2f} vs 期望 {exp.cost_amount:.2f}"
    if entry_date != exp.entry_date:
        return None, f"建仓日对不上: 账本 {entry_date or '(空)'} vs 期望 {exp.entry_date}"

    return {
        "code": exp.code,
        "name": str(sell.get("name") or ""),
        "qty": qty,
        "cost_amount": cost_amount,
        "entry_date": entry_date,
        "cash_back": cash_back,
        "sell_date": str(sell.get("date") or ""),
        "sell_action_id": exp.sell_action_id,
        "restore_id": restore_id,
    }, ""


def _record(op: dict, now_iso: str) -> dict:
    """冲正成交记录。BUY 方向 ⇒ 天然不产生 realized_pnl, 这笔本身不带任何盈亏语义。"""
    qty = int(op["qty"])
    cost = float(op["cost_amount"])
    return {
        # 记在**误卖当日**: 冲正在会计上属于错误发生的那一天, 与被冲正的 SELL 同日成对。
        "date": op["sell_date"],
        "side": "BUY",
        "code": op["code"],
        "name": op["name"],
        # 买回价 = 原建仓成本 ÷ 数量(**不是市价**) —— 这样持仓成本精确复原, 且这笔
        # 记录不会凭空造出盈利。
        "price": round(cost / qty, 4) if qty else 0.0,
        "qty": qty,
        "amount": round(cost, 2),
        # 冲正不是真实市场交易, 不收任何费用(费用已经在被冲正的那笔里扣过了)。
        "fee": 0.0,
        "fee_detail": {"commission": 0.0, "stamp": 0.0, "transfer": 0.0,
                       "impact": 0.0, "total": 0.0},
        "source_action_id": op["restore_id"],
        "reversal_of": op["sell_action_id"],
        "reason": ("系统冲正: 撤销停牌误卖(标的停牌无法实际成交), 对应原SELL的"
                   f"source_action_id={op['sell_action_id']}, 非真实市场交易"),
        # 冲正**执行**的时刻(与 date 是两回事: date 是被冲正错误发生的交易日)
        "restored_at": now_iso,
    }


def restore_suspended_sells(data_dir, *, dry_run: bool = True,
                            account_ids: list[str] | None = None) -> dict:
    '执行(或试算)停牌误卖的冲正'
    from app.services.paper_account import PaperAccount

    plan = _read_plan(data_dir)
    now_iso = datetime.now().isoformat(timespec="seconds")
    by_acct: dict[str, list[_Expected]] = {}
    for e in plan:
        if account_ids and e.account_id not in account_ids:
            continue
        by_acct.setdefault(e.account_id, []).append(e)

    done: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []


    ledger_cash: list[dict] = []

    for aid, exps in by_acct.items():
        try:
            acc = PaperAccount(data_dir, account_id=aid)
        except Exception as e:      # 账户打不开 ⇒ 这个账户整体失败, 不影响其它账户
            failed.append({"account_id": aid, "reason": f"账户打不开: {str(e)[:120]}"})
            ledger_cash.append({"account_id": aid, "status": "账户打不开"})
            continue
        # `_txn()` = 持账户锁 + 锁内重读盘; 校验与写入在同一个事务里, 异常不落盘。
        # ⚠️ 这里直接用 PaperAccount 的内部事务而不是 buy(): 公开的 buy() 会重新计费、
        # 走准入闸、按当日 T+1 冻结新仓 —— 那些对"撤销一笔本不该发生的卖出"都是错的。
        with acc._txn():
            ops: list[dict] = []
            problems: list[str] = []
            for exp in exps:
                op, why = _derive(acc.state, exp)
                if op is None:
                    if why.startswith("已冲正"):     # 幂等跳过, 不是错误
                        skipped.append({"account_id": aid, "code": exp.code,
                                        "reason": why})
                    else:
                        problems.append(f"{exp.code}: {why}")
                    continue
                pos = (acc.state.get("positions") or {}).get(exp.code)
                if pos and int(pos.get("qty") or 0) > 0:
                    problems.append(
                        f"{exp.code}: 该标的当前仍有持仓 {int(pos.get('qty') or 0)} 股, "
                        "账户状态与'误卖后已清空'不符, 需人工确认(不自动合并)")
                    continue
                ops.append(op)
            cash = float(acc.state.get("cash") or 0.0)
            need = round(sum(float(o["cash_back"]) for o in ops), 2)
            if problems:
                failed.append({"account_id": aid, "reason": "; ".join(problems),
                               "applied": False})
                ledger_cash.append({"account_id": aid, "cash": round(cash, 2),
                                    "need": need, "legs": len(ops),
                                    "status": "校验未过, 未执行"})
                continue
            if not ops:
                ledger_cash.append({"account_id": aid, "cash": round(cash, 2),
                                    "need": 0.0, "legs": 0, "status": "无待冲正的笔"})
                continue


            if cash + _MONEY_TOL < need:
                failed.append({
                    "account_id": aid, "applied": False,
                    "reason": (f"现金不足: 需扣回 {need:.2f} 元, 账户现金 {cash:.2f} 元, "
                               f"差 {need - cash:.2f} 元 —— 已中止, 需人工判断"),
                    "cash": round(cash, 2), "need": need,
                    "shortfall": round(need - cash, 2)})
                ledger_cash.append({"account_id": aid, "cash": round(cash, 2),
                                    "need": need, "margin": round(cash - need, 2),
                                    "legs": len(ops), "status": "现金不足, 未执行"})
                continue
            ledger_cash.append({"account_id": aid, "cash": round(cash, 2),
                                "need": need, "margin": round(cash - need, 2),
                                "legs": len(ops),
                                "status": "余量充足(试算)" if dry_run else "已冲正"})
            preview = [{"account_id": aid, "code": o["code"], "qty": o["qty"],
                        "cost_amount": o["cost_amount"], "entry_date": o["entry_date"],
                        "cash_back": o["cash_back"], "restore_id": o["restore_id"]}
                       for o in ops]
            if dry_run:
                done.extend([{**p, "applied": False} for p in preview])
                continue
            recs = []
            for o in ops:
                acc.state["positions"][o["code"]] = {
                    "code": o["code"], "name": o["name"], "qty": int(o["qty"]),
                    # 误卖发生时 available_qty == qty(全是整仓清空, 无 T+1 锁定),
                    # 所以复原成"全部可卖"、未解冻队列为空 —— 就是误卖前一刻的样子。
                    "available_qty": int(o["qty"]),
                    "cost_amount": float(o["cost_amount"]),
                    "entry_date": o["entry_date"],
                    "unsettled_lots": [],
                }
                acc.state["cash"] = float(acc.state.get("cash") or 0.0) - float(o["cash_back"])
                rec = _record(o, now_iso)
                acc.state["trades"].append(rec)
                recs.append(rec)
            acc._save()
            for rec in recs:      # 影子写在落盘之后(文件才是真源), 与 buy/sell 同序
                acc._shadow(rec)
            logger.warning("停牌误卖冲正已写入 %s: %d 笔, 扣回现金 %.2f 元",
                           aid, len(recs), need)
            done.extend([{**p, "applied": True} for p in preview])

    return {
        "dry_run": bool(dry_run),
        "planned": len([e for e in plan
                        if not account_ids or e.account_id in account_ids]),
        "restored": done, "restored_n": len(done),
        "skipped": skipped, "skipped_n": len(skipped),
        "failed": failed, "failed_n": len(failed),
        # 逐账户现金台账(成功的也报): cash=当前现金 / need=本账户需扣回合计 /
        # margin=扣完还剩多少。dry_run 跑一次就能回答"里有没有哪个账户钱不够"。
        "cash_ledger": ledger_cash,
        "warnings": [_WARN_CONCURRENCY],
        "note": "原始 SELL 和 realized_pnl 保留在账本中，统计时排除冲正配对。",
    }
