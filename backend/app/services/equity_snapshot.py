'每日盯市权益快照'
from __future__ import annotations

import json
import logging
from datetime import date as _date
from pathlib import Path

logger = logging.getLogger(__name__)


def _path(data_dir, account_id: str) -> Path:
    return Path(data_dir) / "equity" / f"{account_id}.jsonl"


def record(data_dir, account_id: str, *, cash: float, market_value: float,
           initial: float, as_of: str | None = None,
           priced: int = 0, missing: int = 0) -> dict:
    '写入(或覆盖)某账户某日的权益快照'
    d = as_of or _date.today().isoformat()
    rec = {"date": d, "cash": round(float(cash), 2),
           "market_value": round(float(market_value), 2),
           "total": round(float(cash) + float(market_value), 2),
           "initial": round(float(initial), 2),
           "priced": int(priced), "missing": int(missing),
           "valuation": "cost_fallback" if missing else "priced"}
    p = _path(data_dir, account_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = {r["date"]: r for r in load(data_dir, account_id)}
    rows[d] = rec
    from app.services.atomic_io import atomic_write_text
    atomic_write_text(p, "\n".join(json.dumps(r, ensure_ascii=False)
                                   for r in (rows[k] for k in sorted(rows))) + "\n")
    return rec


def load(data_dir, account_id: str) -> list[dict]:
    """读某账户的逐日权益(按日期升序)。缺失/坏行跳过, 绝不抛。"""
    p = _path(data_dir, account_id)
    if not p.exists():
        return []
    out = []
    try:
        for ln in p.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                r = json.loads(ln)
            except Exception:
                continue          # 坏行跳过: 一行坏掉不该让整条曲线消失
            if r.get("date"):
                out.append(r)
    except Exception as e:
        logger.debug("权益快照读取失败 %s: %s", account_id, e)
        return []
    return sorted(out, key=lambda r: r["date"])


#: 今日盈亏拿不到数字时的状态码。前端据此显示「—」而**不是伪装成 0**。
TODAY_PNL_OK = "ok"
TODAY_PNL_NO_BASELINE = "no_baseline"                      # 没有上一交易日快照
TODAY_PNL_COST_FALLBACK_BASELINE = "cost_fallback_baseline"  # 基线那天有持仓缺价
TODAY_PNL_UNPRICED = "unpriced"                            # 今天有持仓缺价


def previous_close(data_dir, account_id: str, before: str) -> dict | None:
    '`before`(YYYY-MM-DD)**之前**最后一条收盘权益快照; 没有则 None'
    rows = [r for r in load(data_dir, account_id)
            if str(r.get("date") or "") < str(before)]
    return rows[-1] if rows else None


def today_pnl(data_dir, account_id: str, *, total_asset: float,
              all_priced: bool, today: str | None = None) -> dict:
    '今日盈亏 = 当前盯市总资产 − 上一交易日收盘权益'
    d = str(today or _date.today().isoformat())
    base = previous_close(data_dir, account_id, d)
    prev_total = float(base.get("total") or 0.0) if base else 0.0


    if base is None or prev_total <= 0:
        return {"today_pnl": None, "today_pnl_pct": None,
                "today_pnl_status": TODAY_PNL_NO_BASELINE,
                "today_pnl_base_date": None}
    if not all_priced:
        return {"today_pnl": None, "today_pnl_pct": None,
                "today_pnl_status": TODAY_PNL_UNPRICED,
                "today_pnl_base_date": base.get("date")}
    pnl = float(total_asset) - prev_total
    return {
        "today_pnl": round(pnl, 2),
        # 分母是**昨收总资产**(日收益率), 与 total_pnl_pct 的初始资金分母不同 ——
        # 刻意的: 那条答"建仓至今赚了几成", 这条答"今天赚了百分之几"。
        "today_pnl_pct": round(pnl / prev_total * 100, 2),
        "today_pnl_status": (TODAY_PNL_COST_FALLBACK_BASELINE
                             if base.get("valuation") == "cost_fallback"
                             else TODAY_PNL_OK),
        "today_pnl_base_date": base.get("date"),
    }


def _curve_start(rows: list[dict]) -> float | None:
    '曲线起点 = 首条快照记录的 `initial`(账户 initial_cash)'
    for r in rows:
        try:
            v = float(r.get("initial") or 0)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return None


def drawdown(rows: list[dict], current_total: float | None = None) -> float:
    '按**真实权益曲线**算最大回撤(0~1)'
    totals = [float(r.get("total") or 0) for r in rows if r.get("total")]
    if current_total is not None:
        totals.append(float(current_total))
    if not totals:
        return 0.0
    start = _curve_start(rows)
    if start is not None:            # 拿不到(老快照没写 initial)就退回"首个快照当起点"
        totals.insert(0, start)
    peak, mdd = totals[0], 0.0
    for t in totals:
        peak = max(peak, t)
        if peak > 0:
            mdd = max(mdd, (peak - t) / peak)
    return round(mdd, 6)


def snapshot_all_models(data_dir, store, last_prices: dict[str, float],
                        as_of: str | None = None) -> dict:
    """为所有有账户的模型落当日权益快照。返回 {written, skipped, errors}。

    盘后调用。单个账户失败不影响其他(逐账户 try) —— 快照是观测产物, 绝不能因为它
    炸掉盘后流程。
    """
    from app.services.paper_account import PaperAccount
    n = {"written": 0, "skipped": 0, "errors": 0}
    for m in store.list():
        acc_id = f"model_{m.id}"
        if not (Path(data_dir) / "paper" / f"{acc_id}.json").exists():
            n["skipped"] += 1
            continue
        try:
            acc = PaperAccount(data_dir, initial_cash=m.initial_capital, account_id=acc_id)
            held = [c for c, p in (acc.state.get("positions") or {}).items()
                    if int(p.get("qty") or 0) > 0]
            miss = [c for c in held if not last_prices.get(c)]
            snap = acc.snapshot(last_prices)
            record(data_dir, acc_id, cash=snap.get("cash", 0),
                   market_value=snap.get("market_value", 0),
                   initial=float(acc.state.get("initial_cash") or m.initial_capital),
                   as_of=as_of, priced=len(held) - len(miss), missing=len(miss))
            if miss:
                # 不静默: 缺价快照会被 live_metrics 当真实权益用来算回撤
                logger.warning("权益快照缺价(model=%s): %d/%d 持仓按成本价计入 %s",
                               m.id, len(miss), len(held), miss[:5])
                n["cost_fallback"] = n.get("cost_fallback", 0) + 1
            n["written"] += 1
        except Exception as e:
            n["errors"] += 1
            logger.warning("权益快照失败(model=%s): %s", m.id, str(e)[:80])
    return n
