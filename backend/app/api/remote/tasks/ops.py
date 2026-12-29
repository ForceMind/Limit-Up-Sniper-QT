'ops 批次(P4-1 增量 B 第三批): 7 个运维杂项任务, 原样搬自 `_run_task_body`'
from __future__ import annotations

import datetime as _dt
import json as _json
from pathlib import Path

from fastapi import HTTPException

from app.api.remote.common import _submit_remote
from app.api.remote.tasks import Ctx, register


@register("delete_front_user")
def delete_front_user(c: Ctx) -> dict:
    # 前端用户删除(测试/临时账号清理, 如 difftest_tmp)。X-API-Key 保护。
    from app.services import frontend_users
    uname = str(c.q("username", "")).strip()
    if not uname:
        raise HTTPException(status_code=400, detail="缺 username")
    return {"task": c.task, **frontend_users.delete_user(c.dd, uname)}


@register("account_trades")
def account_trades(c: Ctx) -> dict:


    from app.services.control_store import account_trades as _atrades
    from app.services.paper_account import PaperAccount
    aid = str(c.q("account_id", "")).strip()
    if not aid:
        raise HTTPException(status_code=400,
                            detail="缺 account_id(如 model_m_xxx / user_<名>_m_xxx / account)")
    acct_file = Path(c.dd) / "paper" / f"{aid}.json"
    if not acct_file.exists() and aid != "account":
        raise HTTPException(status_code=404, detail=f"账户文件不存在: {aid}")
    try:
        days_n = max(1, min(60, int(c.q("days", 3))))
        lim = max(1, min(1000, int(c.q("limit", 200))))
    except (TypeError, ValueError):
        days_n, lim = 3, 200
    from datetime import date as _date_at
    from datetime import timedelta as _td_at
    cutoff = (_date_at.today() - _td_at(days=days_n - 1)).isoformat()
    acc = PaperAccount(c.dd, account_id=aid)   # 只读用途; 不调 settle/buy/sell
    rows = [t for t in _atrades(c.dd, acc)
            if str(t.get("date", "")) >= cutoff][-lim:]
    return {"task": c.task, "account_id": aid, "since": cutoff,
            "count": len(rows), "trades": rows,
            "note": "只读; 跟随账户与模型账户是两个账本, 数量按用户资金比例换算属设计行为"}


@register("outbox_records")
def outbox_records(c: Ctx) -> dict:


    import json as _json

    from app.services.model_runner import _actions_path
    mid = str(c.q("model_id", "")).strip()
    if not mid or not c.store.get(mid):
        raise HTTPException(status_code=404, detail="模型不存在")
    p = _actions_path(c.dd, mid)
    if not p.exists():
        return {"task": c.task, "model_id": mid, "total": 0, "records": []}
    records = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            records.append(_json.loads(ln))
        except Exception:
            continue
    action_ids = c.q("action_ids", None)
    if action_ids:
        if isinstance(action_ids, str):
            action_ids = [s.strip() for s in action_ids.split(",") if s.strip()]
        # 与 restore_suspended_sells 的 account_ids 同一道闸: 非list/非str的畸形值
        # (如误传数字/布尔)不能让 `for x in action_ids` 直接抛未捕获TypeError变成
        # 裸500——明确报400, 说清楚要什么格式。
        if not isinstance(action_ids, list):
            raise HTTPException(status_code=400,
                                detail="action_ids 需为数组或逗号分隔字符串")
        wanted = {str(x) for x in action_ids}
        records = [r for r in records if str(r.get("action_id") or "") in wanted]
    try:
        limit = max(1, min(500, int(c.q("limit", 200))))
    except (TypeError, ValueError):
        limit = 200
    return {"task": c.task, "model_id": mid, "total": len(records),
            "records": records[-limit:]}


@register("restore_suspended_sells")
def restore_suspended_sells(c: Ctx) -> dict:


    from app.services.suspended_sell_restore import restore_suspended_sells as _restore
    raw = c.q("dry_run", True)
    dry = raw if isinstance(raw, bool) else str(raw).strip().lower() not in (
        "0", "false", "no", "off")
    aids = c.q("account_ids", None)
    if isinstance(aids, str):
        aids = [s.strip() for s in aids.split(",") if s.strip()]
    if aids is not None and not isinstance(aids, list):
        raise HTTPException(status_code=400, detail="account_ids 需为数组或逗号分隔字符串")
    try:
        return {"task": c.task, **_restore(c.dd, dry_run=dry, account_ids=aids)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@register("analyze_backlog")
def analyze_backlog(c: Ctx) -> dict:
    # 补分析新闻积压(历史/当日未分析), 后台限流分批(可恢复)。用户报"刚抓取显示未分析"。
    from app.services.news_ai import run_backlog_analysis
    try:
        max_batches = int(c.q("batches", 20))
    except (TypeError, ValueError):
        max_batches = 20

    def _backlog_fn(ctx):
        return run_backlog_analysis(c.dd, max_batches)
    return _submit_remote(c.task, "backlog_ai", _backlog_fn,
                          f"新闻积压补分析(最多{max_batches}批, 可恢复), 进度见系统日志")


@register("control_backfill")
def control_backfill(c: Ctx) -> dict:
    # 控制面历史回填(方案B第2步前置): 文件既有数据灌进影子库对齐基线(幂等可重跑)
    from app.services.control_store import backfill_from_files
    return {"task": c.task, **backfill_from_files(c.dd)}


@register("control_read_switch")
def control_read_switch(c: Ctx) -> dict:


    from app.services.control_store import MIN_STREAK_FLOOR, read_enabled, set_read_enabled
    if "on" not in c.body:


        return {"task": c.task, "read_from_db": read_enabled(c.dd), "coverage": {
            "switched": ["trades(展示读)", "outbox", "run_markers", "follows"],
            "still_file_authoritative": [
                "账户事务性读改写(cash/positions/T+1可卖量): buy/sell 走 "
                "PaperAccount._load/_save; 账户 JSON 是一个整体, 单独换源会破坏"
                "cash/positions/trades 的原子一致性"],
            "db_has_state_tables": True,
            "note": "accounts/positions 表已建并双写(read_account_state 可读), 但"
                    "**事务路径尚未接** —— 那是方案B之后的独立一步, 涉及原子性与"
                    "并发锁, 需单独设计与演练。",
        }}
    try:
        ms = max(int(c.q("min_streak", MIN_STREAK_FLOOR)), MIN_STREAK_FLOOR)
    except (TypeError, ValueError):
        ms = MIN_STREAK_FLOOR
    return {"task": c.task,
            **set_read_enabled(c.dd, bool(c.body.get("on")), min_streak=ms)}


@register("control_consistency")
def control_consistency(c: Ctx) -> dict:
    # 控制面SQLite双写一致性报告(方案B第2步验证工具): 文件真源 vs 影子库
    from app.services.control_store import consistency_report
    return {"task": c.task, **consistency_report(c.dd)}


@register("realtime_set")
def realtime_set(c: Ctx) -> dict:
    # 远程开/关实时行情(X-API-Key): admin 登录不可用时用它控制, 也便于运维。
    qs = getattr(c.request.app.state, "quote_service", None)
    if qs is None:
        raise HTTPException(status_code=503, detail="quote_service 未就绪")
    want = str(c.q("enable", "true")).strip().lower() in ("1", "true", "yes", "on")
    if want:
        qs.enable()
    else:
        qs.disable()


    from app.services import preferences as _pref
    return {
        "task": c.task, "requested_enable": want,
        "pref_enabled": _pref.get_realtime_quotes_enabled(),
        "qs_running": bool(getattr(qs, "_running", False)),
        "is_realtime_allowed": qs.is_realtime_allowed(),
    }


@register("limit_fill_audit")
def limit_fill_audit(c: Ctx) -> dict:
    '只读: 扫描各模型账户的买入, 找出**成交价已达涨停判定线**的那些笔'
    from app.services.limit_rules import limit_line
    from app.services.price_lookup import _query_prev_closes
    try:
        days_n = max(1, min(180, int(c.q("days", 30))))
        lim = max(1, min(2000, int(c.q("limit", 500))))
    except (TypeError, ValueError):
        days_n, lim = 30, 500
    prefix = str(c.q("account_prefix", "model_")).strip() or "model_"
    code_filter = str(c.q("code", "")).strip()
    cutoff = (_dt.date.today() - _dt.timedelta(days=days_n)).isoformat()

    paper = Path(c.dd) / "paper"
    if not paper.exists():
        return {"task": c.task, "scanned": 0, "flagged": [], "unknown": [], "note": "无账户目录"}

    buys: list[dict] = []
    for f in sorted(paper.glob(f"{prefix}*.json")):
        try:
            st = _json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for t in (st.get("trades") or []):
            if t.get("side") != "BUY" or str(t.get("date") or "") < cutoff:
                continue
            if code_filter and str(t.get("code") or "") != code_filter:
                continue
            buys.append({"account": f.stem, "date": t.get("date"), "code": t.get("code"),
                         "name": t.get("name", ""), "price": float(t.get("price") or 0),
                         "qty": t.get("qty"), "action_id": t.get("source_action_id", "")})
    buys.sort(key=lambda b: (b["date"], b["code"]))
    if not code_filter:      # code 过滤时命中数天然很少, 全展示不截断
        buys = buys[-lim:]

    # 前收按 (date, code) 批量取, 一天一次查询(逐笔查会把 duckdb 打爆)
    by_day: dict[str, set] = {}
    for b in buys:
        by_day.setdefault(b["date"], set()).add(b["code"])
    prev: dict[tuple, float] = {}
    errs: dict[str, str] = {}
    for day, codes in by_day.items():
        vals, err = _query_prev_closes(c.dd, sorted(codes), day)
        if err:
            errs[day] = err
        for code, v in vals.items():
            prev[(day, code)] = float(v)

    flagged, unknown, detail = [], [], []
    for b in buys:
        pc = prev.get((b["date"], b["code"]))
        line = limit_line(b["code"])
        if not pc or pc <= 0 or b["price"] <= 0:
            rec = {**b, "limit_line": line, "why": errs.get(b["date"], "该日无前收数据")}
            unknown.append(rec)
            if code_filter:
                detail.append({**rec, "verdict": "unknown"})
            continue
        chg = b["price"] / pc - 1
        rec = {**b, "prev_close": pc, "chg": round(chg, 6), "limit_line": line}
        if chg >= line:
            flagged.append(rec)
            if code_filter:
                detail.append({**rec, "verdict": "flagged"})
        elif code_filter:
            detail.append({**rec, "verdict": "below_line"})

    out = {"task": c.task, "days": days_n, "scanned": len(buys),
           "flagged_count": len(flagged), "unknown_count": len(unknown),
           "flagged": flagged, "unknown": unknown[:100],
           "note": "flagged = 成交价已达该板块涨停判定线(与下单闸同一套判据)"}
    if code_filter:
        out["detail"] = detail   # 该代码全部买入的逐笔判定, 不管达没达线
    return out
