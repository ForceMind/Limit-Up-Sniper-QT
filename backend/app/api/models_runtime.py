'模型运行数据**只读** API(阶段2: 券商式模型详情页/列表页的后端接线)'
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

# `_store` 直接复用 models.py 那一份(同一个 ModelStore 构造口径), 不在这里另写一遍 ——
# 两份"模型库从哪读"的实现迟早会分叉。
from app.api.models import _store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/models", tags=["models"])

_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _model_or_404(request: Request, model_id: str):
    m = _store(request).get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    return m


def _build_args(request: Request) -> dict:
    '`model_runtime_view.build()` 的通道参数'
    from app.api.compat import _last_prices
    repo = request.app.state.repo
    return {"repo": repo,
            "last_prices_fn": lambda codes: _last_prices(request, codes)}


# ---------------------------------------------------------------------------
# 1) 单模型运行全貌 + 同期市场逐日曲线
# ---------------------------------------------------------------------------

_MARKET_CURVE_CALIBER = (
    "同期市场逐日等权复利(与 benchmark.market_return **同一条序列、同一把缓存**, "
    "见 benchmark_caliber)。cum_return 为自 benchmark.start 收盘起算的累计收益率, "
    "末点必然等于 benchmark.market_return。窗口 =(首笔成交日, 行情最后一日]。")


def _market_curve(repo, benchmark: dict, lm: dict) -> tuple[list | None, dict]:
    '基准线的逐点序列'
    from app.services import model_runtime_view as mv
    st = {"available": False, "reason": "", "points": 0,
          "source": "model_runtime_view._market_series(与 benchmark 同一序列)",
          "caliber": _MARKET_CURVE_CALIBER}
    if not benchmark.get("available"):
        st["reason"] = benchmark.get("reason") or "同期市场基准不可用, 无从画基准线"
        return None, st
    first = str(lm.get("first_trade") or "")
    if not first:
        st["reason"] = "该模型尚无成交, 没有可对齐的基准窗口"
        return None, st
    series, err = mv._market_series(repo, first)
    if err:
        st["reason"] = err
        return None, st
    idx = mv._market_index(series)
    dates = idx["dates"]
    if not dates:
        st["reason"] = "行情库无可用日线数据"
        return None, st
    lo, hi = mv._slice(idx, first, dates[-1])
    if hi <= lo:
        st["reason"] = f"首笔成交({first})之后行情库无交易日, 窗口为空"
        return None, st
    cum = idx["pct"]
    base = cum[lo]
    if not base:
        st["reason"] = "基准前缀积起点为 0, 无法归一(行情数据异常)"
        return None, st
    curve = [{"date": dates[i], "cum_return": round(cum[i + 1] / base - 1.0, 6)}
             for i in range(lo, hi)]
    st.update(available=True, points=len(curve), reason="",
              start=benchmark.get("start"), end=benchmark.get("end"))
    return curve, st


@router.get("/{model_id}/runtime")
def model_runtime(request: Request, model_id: str,
                  equity_points: int = Query(default=120, ge=0, le=2000),
                  decisions: int = Query(default=20, ge=0, le=500)):
    '单模型运行全貌(详情页数据源) = `model_runtime_view.build()` 的**单模型条目**'
    m = _model_or_404(request, model_id)
    from app.services import model_runtime_view as mv
    repo = request.app.state.repo
    res = mv.build(repo.store.data_dir, [m], equity_points=equity_points,
                   decisions=decisions, detail=True, **_build_args(request))
    entry = (res.get("models") or [{}])[0]
    # models/count 是"列表模式"的壳, 单模型接口平铺开更好用; 其余顶层字段(as_of/
    # market_regime/各 legend/口径说明/warnings/artifacts/decision_scan)全部保留 ——
    # 那些正是"这个数字能不能拿来下结论"的依据, 砍掉就又变成一堆孤零零的数。
    out = {k: v for k, v in res.items() if k not in ("models", "count")}
    out.update(entry)
    curve, curve_status = _market_curve(repo, entry.get("benchmark") or {},
                                        entry.get("live_metrics") or {})
    out["market_curve"] = curve
    out["market_curve_status"] = curve_status
    if curve is None:
        out.setdefault("warnings", []).append(
            f"同期市场逐日曲线不可用: {curve_status['reason']}")
    return out


# ---------------------------------------------------------------------------
# 2) 全部模型摘要(列表页迷你图/超额列) —— 60 秒进程内缓存
# ---------------------------------------------------------------------------

_SUMMARY_TTL = 60.0
_SUMMARY_CACHE_MAX = 16          # key=(data_dir, listed_only, equity_points), 个位数条目
_summary_lock = threading.Lock()
_summary_cache: dict[tuple, tuple[float, dict]] = {}


_SUMMARY_OMITTED = (
    "决策明细与决策计数(decisions 段)、持仓明细、暴露披露、产物指纹 —— 列表页用不到, "
    "要看去 /api/models/{id}/runtime。equity.curve 只给最近 equity_points 点。")


def _reset_summary_cache() -> None:
    """清空摘要缓存(测试用: 同一进程内换一套数据必须清, 否则读到上一份)。"""
    with _summary_lock:
        _summary_cache.clear()


def _slim_benchmark(b: dict) -> dict:
    '基准段裁剪: 保留能下结论所必需的项, 砍掉长文本(caveat/legend 顶层各有一份)'
    ex = b.get("exposure") or {}
    return {
        "available": bool(b.get("available")),
        "reason": b.get("reason") or "",
        "start": b.get("start") or "", "end": b.get("end") or "",
        "trading_days": b.get("trading_days"),
        "model_return": b.get("model_return"),
        "market_return": b.get("market_return"),
        "excess": b.get("excess"),
        "excess_status": b.get("excess_status") or "unavailable",
        "market_return_at_exposure": b.get("market_return_at_exposure"),
        "exposure_adjusted_excess": b.get("exposure_adjusted_excess"),
        "cash_effect": b.get("cash_effect"),
        "exposure": {"method": ex.get("method") or "unavailable",
                     "avg_exposure": ex.get("avg_exposure"),
                     "approximate": bool(ex.get("approximate")),
                     "days_in_market_pct": ex.get("days_in_market_pct"),
                     "reason": ex.get("reason") or ""},
    }


def _summary_item(e: dict) -> dict:
    eq = e.get("equity") or {}
    run = e.get("run") or {}
    follow = e.get("follow") or {}
    return {
        "id": e.get("id"), "name": e.get("name"), "source": e.get("source"),
        "status": e.get("status"), "listed": e.get("listed"),
        "listed_at": e.get("listed_at"), "created_at": e.get("created_at"),
        "strategy_id": e.get("strategy_id"), "model_kind": e.get("model_kind"),
        "initial_capital": e.get("initial_capital"),
        # live_metrics 原样透传: has_live=False 时它自己就是全 0 + has_live 标记,
        # 前端据此显示「—」(见 §4 的不造数约定), 这里不再二次加工。
        "live_metrics": e.get("live_metrics"),
        "benchmark": _slim_benchmark(e.get("benchmark") or {}),
        "equity": {"points": eq.get("points", 0),
                   "first_date": eq.get("first_date", ""),
                   "first_total": eq.get("first_total"),
                   "last_date": eq.get("last_date", ""),
                   "last_total": eq.get("last_total"),
                   "cost_fallback_days": eq.get("cost_fallback_days", 0),
                   "curve": eq.get("curve") or []},
        "follow": {"followers": follow.get("followers", 0),
                   "source_ok": follow.get("source_ok", True)},
        "run": {"last_run_date": run.get("last_run_date", ""),
                "ran_today": run.get("ran_today", False),
                "source_ok": run.get("source_ok", True)},
    }


def _build_summary(request: Request, listed_only: bool, equity_points: int) -> dict:
    from app.services import model_runtime_view as mv
    repo = request.app.state.repo
    models = _store(request).list()
    if listed_only:
        models = [m for m in models if m.listed]
    res = mv.build(repo.store.data_dir, models, equity_points=equity_points,
                   # decisions=0: 不保留任何决策原文(列表页用不到)
                   decisions=0, detail=True, **_build_args(request))
    return {
        "as_of": res.get("as_of"),
        "count": res.get("count", 0),
        "listed_only": bool(listed_only),
        "equity_points": int(equity_points),
        "items": [_summary_item(e) for e in (res.get("models") or [])],
        "market_regime": res.get("market_regime"),
        "excess_status_legend": res.get("excess_status_legend"),
        "benchmark_caliber": res.get("benchmark_caliber"),
        "omitted": _SUMMARY_OMITTED,
        "warnings": res.get("warnings") or [],
    }


@router.get("/runtime_summary")
def runtime_summary(request: Request,
                    listed_only: bool = Query(default=False),
                    equity_points: int = Query(default=30, ge=0, le=400),
                    fresh: bool = Query(default=False)):
    '全部模型的运行摘要(列表页迷你图/超额列/跟随数)'
    dd = str(request.app.state.repo.store.data_dir)
    key = (dd, bool(listed_only), int(equity_points))
    now = time.time()
    if not fresh:
        with _summary_lock:
            ent = _summary_cache.get(key)
        if ent is not None and now - ent[0] < _SUMMARY_TTL:
            return {**ent[1], "cached": True,
                    "cache_age_seconds": round(now - ent[0], 1),
                    "cache_ttl_seconds": _SUMMARY_TTL}
    body = _build_summary(request, listed_only, equity_points)
    with _summary_lock:
        if len(_summary_cache) >= _SUMMARY_CACHE_MAX:
            _summary_cache.clear()
        _summary_cache[key] = (time.time(), body)
    return {**body, "cached": False, "cache_age_seconds": 0.0,
            "cache_ttl_seconds": _SUMMARY_TTL}


# ---------------------------------------------------------------------------
# 3) 成交流水(分页 + 费用拆分 + 已实现盈亏)
# ---------------------------------------------------------------------------


class _LedgerView:
    '`control_store.account_trades()` 需要的最小账户视图(只有 account_id + state)'

    __slots__ = ("account_id", "state")

    def __init__(self, account_id: str, state: dict):
        self.account_id = account_id
        self.state = state


def _ledger_trades(data_dir, model_id: str) -> tuple[list[dict], str]:
    '账本成交(时间正序), 返回 (trades, 状态)'
    from app.services import control_store
    from app.services.model_runtime_view import _account_state
    st, ok = _account_state(data_dir, model_id)
    if st is None:
        # (None, True)=账户文件不存在; (None, False)=损坏(未隔离, 保持原样待人工核查)
        return [], "no_account" if ok else "corrupt"
    if not isinstance(st, dict):
        return [], "corrupt"
    rows = control_store.account_trades(data_dir, _LedgerView(f"model_{model_id}", st))
    return [t for t in (rows or []) if isinstance(t, dict)], "ok"


_LEDGER_STATUS_CN = {
    "ok": "",
    "no_account": "该模型还没有模拟盘账户文件(尚未开始试运行/上架), 不是没有成交",
    "corrupt": "模拟盘账户文件损坏(未隔离, 保持原样待人工核查), 成交流水不可信",
}


def _trade_item(t: dict) -> dict:
    """一条成交。费用拆分/已实现盈亏**账本里没有就给 null**(不补 0):
    历史记录里确实有早期成交不带 fee_detail, 补 0 会被读成"这笔没有费用"。"""
    side = str(t.get("side") or "").upper()
    fd = t.get("fee_detail")
    return {
        "date": str(t.get("date") or ""),
        "time": str(t["time"]) if t.get("time") else None,
        "side": side,
        "code": str(t.get("code") or ""),
        "name": str(t.get("name") or ""),
        "price": t.get("price"),
        "qty": t.get("qty"),
        "amount": t.get("amount"),
        "fee": t.get("fee"),
        "fee_detail": fd if isinstance(fd, dict) else None,
        # 已实现盈亏只有卖出记录才有(买入那笔在经济上还没了结)
        "realized_pnl": t.get("realized_pnl") if side == "SELL" else None,
        "source_action_id": str(t.get("source_action_id") or "") or None,
    }


@router.get("/{model_id}/trades")
def model_trades(request: Request, model_id: str,
                 limit: int = Query(default=100, ge=1, le=500),
                 offset: int = Query(default=0, ge=0),
                 side: str = Query(default=""),
                 month: str = Query(default="")):
    '模型账本成交流水(最新在前, 分页)'
    m = _model_or_404(request, model_id)
    side_u = str(side or "").strip().upper()
    if side_u not in ("", "BUY", "SELL"):
        raise HTTPException(status_code=400, detail="side 须为 BUY / SELL 或留空")
    mon = str(month or "").strip()
    if mon and not _MONTH_RE.match(mon):
        raise HTTPException(status_code=400, detail="month 格式须为 YYYY-MM")

    from app.services.stock_names import heal_names
    from app.services.trade_reversal import excluded_trade_ids
    repo = request.app.state.repo
    raw, status = _ledger_trades(repo.store.data_dir, m.id)
    excluded = excluded_trade_ids(raw)
    rows = [t for t in raw
            if str(t.get("source_action_id") or "") not in excluded]
    n_excluded = len(raw) - len(rows)
    if side_u:
        rows = [t for t in rows if str(t.get("side") or "").upper() == side_u]
    if mon:
        rows = [t for t in rows if str(t.get("date") or "")[:7] == mon]
    total = len(rows)
    page = [dict(t) for t in rows[::-1][offset: offset + limit]]   # 最新在前
    # 历史污染的假股票名(盘中信号曾把新闻标题存进 name)按维表真名覆盖 —— 与
    # /actions、/closed_positions 同一处理(改的是这里的副本, 账本文件不动)
    heal_names(repo, page)
    return {
        "model_id": m.id,
        "items": [_trade_item(t) for t in page],
        "total": total, "limit": limit, "offset": offset,
        "side": side_u, "month": mon,
        "order": "date_desc",
        "excluded_reversed": n_excluded,
        "ledger_status": status,
        "ledger_note": _LEDGER_STATUS_CN[status],
    }


# ---------------------------------------------------------------------------
# 4) 生命周期时间线(模型自身时间戳 + ops_audit 事件)
# ---------------------------------------------------------------------------


_AUDIT_LEDGER_STARTED = "2026-08-18"
_AUDIT_COVERAGE_NOTE = (
    f"操作审计账 {_AUDIT_LEDGER_STARTED} 才上线(见 services/ops_audit 起因): "
    "早于 audit_since 的上架/下架/状态变更**没有留痕**, 时间线上的空白只代表"
    "「当时没有账本」, 不代表「没有发生过」。模型自身的 created_at/trial_started_at/"
    "listed_at 是另一条独立线索, 且 listed_at 只存**最近一次**上架(会被覆盖)。")
_AUDIT_SCAN_LIMIT = 200_000       # ops_audit.read 本来就全量读进内存, 这里只是不截断分页

_STATUS_CN = {"candidate": "候选", "running": "试运行", "active": "启用",
              "archived": "归档"}
_FIELD_CN = {"listed": "上架", "status": "状态", "initial_capital": "资金档",
             "artifact_digests": "权重产物指纹", "name": "名称"}
_ACTION_CN = {
    "model_created": "创建模型",
    "model_state_change": "状态变更",
    "task:set_listed": "远程任务: 上架/下架",
    "task:restart_trial": "远程任务: 重新开始试运行",
    "task:model_delete": "远程任务: 删除模型",
}
#: HTTP 中间件记的是 `http:POST /api/models/<id>/xxx` —— 按**后缀**翻译成中文。
_HTTP_SUFFIX_CN = {
    "list": "后台操作: 上架/下架",
    "status": "后台操作: 设置模型状态",
    "bind": "后台操作: 绑定/解绑模拟盘",
    "backtest": "后台操作: 回测评估",
    "reflect": "后台操作: 交割复盘",
}


def _fmt_value(field: str, v) -> str:
    if field == "status":
        return _STATUS_CN.get(str(v), str(v))
    if field == "listed":
        return "已上架" if v else "未上架"
    if field == "artifact_digests":
        return "(指纹变更)"
    return str(v)


def _describe(rec: dict) -> str:

    action = str(rec.get("action") or "")
    detail = rec.get("detail") if isinstance(rec.get("detail"), dict) else {}
    if action == "model_created":
        return (f"创建模型「{detail.get('name') or ''}」"
                f"(状态 {_STATUS_CN.get(str(detail.get('status')), detail.get('status'))}, "
                f"{'已上架' if detail.get('listed') else '未上架'})")
    if action == "model_state_change":
        chg = detail.get("changes") if isinstance(detail.get("changes"), dict) else {}
        parts = [f"{_FIELD_CN.get(k, k)} {_fmt_value(k, v[0])}→{_fmt_value(k, v[1])}"
                 for k, v in chg.items() if isinstance(v, list) and len(v) == 2]
        return "状态变更: " + ("; ".join(parts) if parts else "(无可读的字段变化)")
    if action in _ACTION_CN:
        return _ACTION_CN[action]
    if action.startswith("http:"):
        suffix = action.rstrip("/").rsplit("/", 1)[-1]
        cn = _HTTP_SUFFIX_CN.get(suffix)
        if cn:
            return cn + ("" if rec.get("ok", True) else "(失败)")
        return f"后台写操作: {action[5:]}"
    if action.startswith("task:"):
        return f"远程任务: {action[5:]}"
    return f"操作: {action}"


def _as_dt(s):
    'ISO 字符串 → 带时区的 datetime; 解析不了返回 None(不猜)'
    from datetime import datetime
    try:
        d = datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        from datetime import timedelta, timezone
        d = d.replace(tzinfo=timezone(timedelta(hours=8)))     # 无时区按北京时间
    return d


def _mentions(obj, mid: str, depth: int = 0) -> bool:
    'detail 里是否提到这个 model_id'
    if depth > 4:
        return False
    if isinstance(obj, str):
        return mid in obj
    if isinstance(obj, dict):
        return any(_mentions(v, mid, depth + 1) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_mentions(v, mid, depth + 1) for v in obj)
    return False


@router.get("/{model_id}/lifecycle")
def model_lifecycle(request: Request, model_id: str,
                    limit: int = Query(default=200, ge=1, le=1000)):
    '模型生命周期时间线: 模型自身时间戳 + `ops_audit` 里与该模型相关的事件(升序)'
    m = _model_or_404(request, model_id)
    dd = request.app.state.repo.store.data_dir
    ts_of = {"created_at": m.created_at, "trial_started_at": m.trial_started_at,
             "listed_at": m.listed_at, "updated_at": m.updated_at}
    out = {"model_id": m.id, "name": m.name,
           "model_timestamps": ts_of,
           "audit_ledger_started": _AUDIT_LEDGER_STARTED,
           "audit_coverage_note": _AUDIT_COVERAGE_NOTE,
           "audit_since": None, "audit_since_status": "no_audit_ledger",
           "audit_months": [], "model_predates_audit": None,
           "events": [], "total": 0, "truncated": False, "warnings": []}

    # ops_audit._dir() 会 mkdir —— 本接口只读, 目录不存在时**不调它**(如实报没有账本)
    if not (Path(dd) / "ops_audit").exists():
        out["warnings"].append("尚无操作审计账本目录, 该模型的操作历史无从查起")
        return out

    from app.services import ops_audit
    data = ops_audit.read(dd, limit=_AUDIT_SCAN_LIMIT)
    rows = data.get("items") or []
    out["audit_months"] = data.get("months") or []
    # 审计账的 ts 全部由 ops_audit.record 用同一个 `datetime.now(_CN_TZ)` 写出(单一
    # 偏移), 故取字典序最小即最早; 与模型时间戳比大小时才必须解析(见 _as_dt)。
    stamps = [str(r.get("ts") or "") for r in rows if r.get("ts")]
    if stamps:
        out["audit_since"] = min(stamps)
        out["audit_since_status"] = "first_record"
        created, since = _as_dt(m.created_at), _as_dt(out["audit_since"])
        if created and since:
            out["model_predates_audit"] = created < since
    else:
        out["warnings"].append("审计账本目录存在但一条记录都没有")

    hits = [r for r in rows
            if _mentions(str(r.get("action") or ""), m.id)
            or _mentions(r.get("detail"), m.id)]
    hits.sort(key=lambda r: str(r.get("ts") or ""))
    out["total"] = len(hits)
    out["truncated"] = len(hits) > limit
    out["events"] = [{
        "ts": str(r.get("ts") or ""),
        # actor 原样返回(管理后台内部用), 但绝不写进日志或错误信息
        "actor": str(r.get("actor") or ""),
        "action": str(r.get("action") or ""),
        "description": _describe(r),
        "ok": bool(r.get("ok", True)),
        "detail": r.get("detail"),
    } for r in hits[:limit]]
    if out["model_predates_audit"]:
        out["warnings"].append(
            f"该模型创建于 {m.created_at}, 早于审计账起点 {out['audit_since']} —— "
            "此前的上架/下架/状态变更没有留痕, 时间线在那之前是空白而非「没发生」")
    return out
