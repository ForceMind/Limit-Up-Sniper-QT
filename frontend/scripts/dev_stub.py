#!/usr/bin/env python3
'管理端本地开发桩，监听回环地址并提供合成示例'

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dev_stub_data as shapes
import dev_stub_qtadmin_data as qtadmin_data

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

ACTIONS_LIMIT_DEFAULT = 50
ACTIONS_LIMIT_MAX = 500
DECISIONS_LIMIT_DEFAULT = 100
SSE_HEARTBEAT_SECONDS = 30
RUNTIME_SUMMARY_TTL_SECONDS = 60.0     # 与真后端 models_runtime.py 的 _SUMMARY_TTL 同值


# ---------------------------------------------------------------------------
# Layout 共享端点的最小合法形状(只为让页面不崩, 不冒充真实状态)
# ---------------------------------------------------------------------------

STATIC_SETTINGS = {
    "mode": "free", "tier_label": "桩", "current_endpoint": "stub",
    "probe_log": [], "missing_caps": [], "extras_caps": [],
    "onboarding_completed": True, "ai_provider": "", "ai_base_url": "",
    "ai_api_key_masked": "", "has_ai_key": False, "ai_model": "",
    "ai_user_agent": "stub",
}

STATIC_PREFERENCES = {
    "realtime_quotes_enabled": False, "indices_nav_pinned": False,
    "minute_sync_enabled": False, "minute_sync_days": 0,
    "pipeline_pull_a_share": False, "pipeline_pull_etf": False,
    "pipeline_pull_index": False, "pipeline_index_symbols": "",
    "pipeline_schedule": {"hour": 17, "minute": 0},
    "instruments_schedule": {"hour": 17, "minute": 30},
    "enriched_batch_size": 200, "index_daily_batch_size": 50,
    "limit_ladder_monitor_enabled": False, "depth_polling_interval": 20,
    "depth_finalize_time": {"hour": 15, "minute": 5},
    "review_schedule": {"enabled": False, "hour": 17, "minute": 30},
    "review_push_channels": [], "sse_refresh_pages": {},
    "strategy_monitor_enabled": False, "strategy_monitor_ids": [],
    "system_notify_enabled": False, "sidebar_index_symbols": [],
    "nav_order": [], "nav_hidden": [], "screener_auto_run": False,
}

STATIC_DATA_STATUS = {
    "daily": None, "enriched": None, "index_daily": None, "index_enriched": None,
    "index_instruments": None, "etf_daily": None, "etf_enriched": None,
    "etf_instruments": None, "minute": None, "adj_factor": None, "instruments": None, "financials": None,
    "storage": {"daily_files": 0, "daily_size_mb": 0, "enriched_files": 0, "enriched_size_mb": 0, "total_size_mb": 0},
}

EMPTY_PAPER_ACCOUNT = {
    "cash": 1000000.0, "market_value": 0.0, "total_asset": 1000000.0,
    "total_pnl": 0.0, "total_pnl_pct": 0.0, "positions": [], "recent_trades": [],
}


# ---------------------------------------------------------------------------
# 路由表
# ---------------------------------------------------------------------------

class NotFound(Exception):
    """约定式 404, 携带给前端看的中文说明。"""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


class RouteNotFound(NotFound):
    """路由表里没有这条路径。与"路由存在但资源不存在"分开, 后者不该被写操作的
    兜底 200 吞掉 —— 对不存在的模型下写指令必须报 404, 不能假装成功。"""


def _limit(query, default, maximum):
    raw = (query.get("limit") or [None])[0]
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, maximum))


def _qint(query, key, default, lo, hi):

    raw = (query.get(key) or [None])[0]
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(n, hi))


def _qbool(query, key, default=False):
    raw = (query.get(key) or [None])[0]
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _require_model(store, mid):
    """路径段先解码再查表, 免得 404 文案里出现一串 %e4%b8%8d 的乱码。"""
    mid = unquote(mid)
    if mid not in store.by_id:
        raise NotFound("stub: 模型不存在: %s" % mid)
    return mid


# —— GET: 精确路径表 ——(每个处理函数签名统一为 fn(store, args, query) -> obj)

def _get_models(store, args, query):
    out = [shapes.model_entry(store, mid) for mid in store.by_id]
    for m in out:   # 与后端 runs_daily_strategy 同口径: 盘中/外部调仓模型算不出 DSR
        m["dsr_applicable"] = (m.get("genome") or {}).get("strategy_id") not in ("intraday_news", "bar_nn_portfolio")
    return {"models": out}


def _get_accounts(store, args, query):
    return shapes.accounts_list(store)


def _get_market_gate(store, args, query):
    mr = store.market_regime
    return {"intraday_gate": mr.get("intraday_gate"), "nn_gate": mr.get("nn_gate")}


def _get_decisions(store, args, query):
    mid = (query.get("model_id") or [""])[0]
    date = (query.get("date") or [""])[0]
    limit = _limit(query, DECISIONS_LIMIT_DEFAULT, ACTIONS_LIMIT_MAX)
    items = store.rt_recent_decisions(mid)
    if date:
        items = [d for d in items if str(d.get("ts") or "")[:10] == date]
    return {"items": items[:limit]}


# —— 用户管理页(全部编造数据, 见 dev_stub_qtadmin_data.py 的隐私纪律说明) ——

def _get_qtadmin_users(store, args, query):
    return qtadmin_data.get_users()


def _get_qtadmin_access_log(store, args, query):
    limit = _limit(query, 50, 200)
    offset = _qint(query, "offset", 0, 0, 10 ** 9)
    ip = (query.get("ip") or [""])[0]
    username = (query.get("username") or [""])[0]
    status = (query.get("status") or [""])[0]
    path_kw = (query.get("path_kw") or [""])[0]
    return qtadmin_data.get_access_log(limit, offset, ip, username, status, path_kw)


def _get_qtadmin_banned_ips(store, args, query):
    return qtadmin_data.get_banned_ips()


# —— 阶段2: /runtime /runtime_summary /trades /lifecycle(与真后端 models_runtime.py
# 同一形状, 取数逻辑全在 dev_stub_data.py, 这里只管查询参数解析与缓存包装) ——

def _get_model_runtime(store, args, query):
    mid = _require_model(store, args[0])
    equity_points = _qint(query, "equity_points", 120, 0, 2000)
    decisions = _qint(query, "decisions", 20, 0, 500)
    return shapes.runtime_view(store, mid, equity_points, decisions)


# 60 秒进程内缓存, 与真后端 _summary_cache/_summary_lock 同一分层(锁是因为
# ThreadingHTTPServer 真的多线程并发, 不是摆样子)。
_runtime_summary_lock = threading.Lock()
_runtime_summary_cache = {}   # key=(listed_only, equity_points) -> (存入时刻, body)


def _get_runtime_summary(store, args, query):
    listed_only = _qbool(query, "listed_only")
    equity_points = _qint(query, "equity_points", 30, 0, 400)
    fresh = _qbool(query, "fresh")
    key = (listed_only, equity_points)
    now = time.time()
    if not fresh:
        with _runtime_summary_lock:
            ent = _runtime_summary_cache.get(key)
        if ent is not None and now - ent[0] < RUNTIME_SUMMARY_TTL_SECONDS:
            return {**ent[1], "cached": True, "cache_age_seconds": round(now - ent[0], 1),
                    "cache_ttl_seconds": RUNTIME_SUMMARY_TTL_SECONDS}
    body = shapes.runtime_summary_body(store, listed_only, equity_points)
    with _runtime_summary_lock:
        _runtime_summary_cache[key] = (time.time(), body)
    return {**body, "cached": False, "cache_age_seconds": 0.0,
            "cache_ttl_seconds": RUNTIME_SUMMARY_TTL_SECONDS}


def _get_model_trades(store, args, query):
    mid = _require_model(store, args[0])
    limit = _qint(query, "limit", 100, 1, 500)
    offset = _qint(query, "offset", 0, 0, 10 ** 9)
    side = (query.get("side") or [""])[0]
    month = (query.get("month") or [""])[0]
    return shapes.trades_page(store, mid, limit, offset, side, month)


def _get_model_lifecycle(store, args, query):
    mid = _require_model(store, args[0])
    limit = _qint(query, "limit", 200, 1, 1000)
    return shapes.lifecycle_view(store, mid, limit)


EXACT_GET = {
    "/health": lambda s, a, q: {"status": "ok", "version": "stub", "mode": "stub"},
    "/api/models": _get_models,
    "/api/models/accounts": _get_accounts,
    "/api/models/evolve_runs": lambda s, a, q: {"items": []},
    # 精确路径表在 _dispatch 里先于正则表匹配, "runtime_summary" 不会被下面
    # "^/api/models/([^/]+)$" 那条正则当成 model_id 吃掉(真后端靠路由注册顺序
    # 才能保证这件事, 本桩的分发机制结构上就不存在这个坑)。
    "/api/models/runtime_summary": _get_runtime_summary,
    "/api/qtadmin/market_gate": _get_market_gate,
    "/api/qtadmin/decisions": _get_decisions,
    "/api/qtadmin/users": _get_qtadmin_users,
    "/api/qtadmin/access_log": _get_qtadmin_access_log,
    "/api/qtadmin/banned_ips": _get_qtadmin_banned_ips,
    "/api/paper/account": lambda s, a, q: dict(EMPTY_PAPER_ACCOUNT),
    "/api/settings": lambda s, a, q: dict(STATIC_SETTINGS),
    "/api/capabilities": lambda s, a, q: {"label": "桩", "capabilities": {}},
    "/api/settings/preferences": lambda s, a, q: dict(STATIC_PREFERENCES),
    "/api/settings/preferences/quote-interval":
        lambda s, a, q: {"interval": 20, "min_interval": 5, "max_interval": 120},
    "/api/data/version": lambda s, a, q: {"version": "stub"},
    "/api/data/status": lambda s, a, q: dict(STATIC_DATA_STATUS),
    # 数据健康中心的合成示例
    "/api/data/health": lambda s, a, q: {
        "checked_at": "2025-06-05T16:30:00", "overall": "stale", "items": [
            {"key": "daily_k", "label": "全市场日K", "status": "stale", "as_of": "2025-06-04", "detail": {},
             "reason": "示例：最近一个完整交易日是 2025-06-04"},
            {"key": "enriched", "label": "日线指标(enriched)", "status": "stale", "as_of": "2025-06-04",
             "detail": {}, "reason": "最近一个完整交易日是 2025-06-04, 应有 2025-06-05"},
            {"key": "pipeline", "label": "盘后数据管道", "status": "degraded", "as_of": "2025-06-05T07:30:00Z",
             "detail": {}, "reason": "示例：盘后日线同步未完成"},
            {"key": "upstream", "label": "上游取数(必盈)", "status": "ok", "as_of": None, "detail": {}, "reason": ""},
            {"key": "barnn_archive", "label": "5分钟K归档(bar-NN)", "status": "degraded", "as_of": "2025-06-05",
             "detail": {}, "reason": "示例：缺少最近交易日的归档"},
            {"key": "realtime", "label": "全市场实时快照", "status": "ok", "as_of": None, "detail": {},
             "reason": "非交易时段, 不检查"}]},
    "/api/intraday/status": lambda s, a, q: {
        "enabled": False, "running": False, "interval_s": 20, "symbol_count": 0,
        "quote_age_ms": None, "is_trading_hours": False, "last_fetch_ms": None,
    },
    "/api/intraday/indices": lambda s, a, q: {"rows": [], "count": 0},
    "/api/analysis-menus": lambda s, a, q: {"items": []},
    "/api/alerts": lambda s, a, q: {"alerts": [], "total": 0},
    "/api/pipeline/jobs": lambda s, a, q: {"active_id": None, "jobs": []},
}


# —— GET: 正则表 ——

def _get_model_one(store, args, query):
    return shapes.model_to_json(store, _require_model(store, args[0]))


def _get_model_detail(store, args, query):
    mid = _require_model(store, args[0])
    out = shapes.model_to_json(store, mid)
    out["run_curve"] = shapes.run_curve(store, mid)
    out["account"] = shapes.account_summary(store, mid)
    out["actions"] = shapes.action_rows(store, mid)      # 全量, 不截断
    return out


def _get_model_account(store, args, query):
    return shapes.account_snapshot(store, _require_model(store, args[0]))


def _get_model_actions(store, args, query):
    mid = _require_model(store, args[0])
    return {"items": shapes.action_rows(store, mid, _limit(query, ACTIONS_LIMIT_DEFAULT, ACTIONS_LIMIT_MAX))}


def _get_model_closed(store, args, query):
    mid = _require_model(store, args[0])
    items = shapes.closed_positions(store, mid)
    return {"model_id": mid, "items": items, "total": len(items)}


def _get_evolve_run(store, args, query):
    raise NotFound("stub 未实现: /api/models/evolve_runs/%s" % args[0])


REGEX_GET = [
    (re.compile(r"^/api/models/evolve_runs/([^/]+)$"), _get_evolve_run),
    (re.compile(r"^/api/models/([^/]+)/detail$"), _get_model_detail),
    (re.compile(r"^/api/models/([^/]+)/account$"), _get_model_account),
    (re.compile(r"^/api/models/([^/]+)/actions$"), _get_model_actions),
    (re.compile(r"^/api/models/([^/]+)/closed_positions$"), _get_model_closed),
    (re.compile(r"^/api/models/([^/]+)/reflections$"), lambda s, a, q: {"items": []}),
    (re.compile(r"^/api/models/([^/]+)/runtime$"), _get_model_runtime),
    (re.compile(r"^/api/models/([^/]+)/trades$"), _get_model_trades),
    (re.compile(r"^/api/models/([^/]+)/lifecycle$"), _get_model_lifecycle),
    (re.compile(r"^/api/models/([^/]+)$"), _get_model_one),
]


# —— 写操作: 只打日志, 不改内存状态(个别端点仅在响应里覆盖字段) ——

EXACT_POST = {
    "/api/models/seed": lambda s, a, b: {"created": [], "count": 0},
    "/api/models/evolve": lambda s, a, b: {"status": "ok", "run_id": "stub_run", "note": "桩"},
    "/api/models/run_daily": lambda s, a, b: {"ran": 0, "results": []},
    "/api/models/cleanup": lambda s, a, b: {"status": "ok", "removed": 0, "names": []},
    "/api/models/import": lambda s, a, b: {
        "status": "ok", "format": "stub", "imported": 0,
        "skipped": 0, "failed": 0, "items": [],
    },
    "/api/models/import_legacy": lambda s, a, b: {"status": "ok", "imported": 0, "total_in_seed": 0},
    "/api/paper/buy": lambda s, a, b: {"status": "ok", "cash": 1000000.0},
    "/api/paper/sell": lambda s, a, b: {"status": "ok", "cash": 1000000.0},
}


def _post_model_list(store, args, body):
    out = shapes.model_entry(store, _require_model(store, args[0]))
    if isinstance(body, dict) and "listed" in body:
        out["listed"] = bool(body["listed"])
    return out


def _post_model_status(store, args, body):
    out = shapes.model_entry(store, _require_model(store, args[0]))
    if isinstance(body, dict) and body.get("status"):
        out["status"] = body["status"]
    return out


def _post_model_backtest(store, args, body):
    return shapes.model_entry(store, _require_model(store, args[0]))


def _post_qtadmin_reset_password(store, args, body):
    # username(args[0]) 只用来打日志(_do_write 已经打印过整行请求), 响应形状
    # 不依赖具体用户名——契约同真后端 frontend_users.set_password()。
    return qtadmin_data.reset_password_response(body if isinstance(body, dict) else {})


REGEX_POST = [
    (re.compile(r"^/api/models/([^/]+)/list$"), _post_model_list),
    (re.compile(r"^/api/models/([^/]+)/status$"), _post_model_status),
    (re.compile(r"^/api/models/([^/]+)/backtest$"), _post_model_backtest),


    (re.compile(r"^/api/qtadmin/users/([^/]+)/reset_password$"), _post_qtadmin_reset_password),
]

REGEX_DELETE = [
    (re.compile(r"^/api/models/([^/]+)$"), lambda s, a, b: {"status": "ok", "deleted": a[0]}),
]


# ---------------------------------------------------------------------------
# HTTP Handler
# ---------------------------------------------------------------------------

class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dev_stub"
    store = None      # 由 main 注入

    # 关掉默认的 stderr 日志, 换成自己的一行式 stdout 访问日志
    def log_message(self, fmt, *args):
        pass

    def _access(self, status):
        print("%s %s %s" % (self.command, self.path, status), flush=True)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self._access(status)

    def _read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            return b""
        return self.rfile.read(n)

    # —— SSE: 长连接心跳, 不这么做 EventSource 会每 3 秒重连刷屏 ——
    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True   # 无 Content-Length, 由连接关闭界定响应体
        self._access(200)
        try:
            self.wfile.write(b": stub\n\n")
            self.wfile.flush()
            while True:
                time.sleep(SSE_HEARTBEAT_SECONDS)
                self.wfile.write(b": heartbeat\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            return   # 客户端断开: 静默退出这条线程

    def _dispatch(self, exact_table, regex_table, extra):
        """按 精确路径表 → 正则表 的顺序分发; 找不到就抛 NotFound。"""
        parsed = urlparse(self.path)
        path = parsed.path
        fn = exact_table.get(path)
        if fn is not None:
            return fn(self.store, (), extra(parsed))
        for pattern, handler in regex_table:
            m = pattern.match(path)
            if m:
                return handler(self.store, m.groups(), extra(parsed))
        raise RouteNotFound("stub 未实现: %s" % path)

    def _handle(self, exact_table, regex_table, extra, default=None):
        try:
            try:
                payload = self._dispatch(exact_table, regex_table, extra)
            except RouteNotFound:

                if default is None:
                    raise
                payload = default
            self._send_json(200, payload)
        except NotFound as exc:
            self._send_json(404, {"detail": exc.detail})
        except Exception as exc:                      # 任何异常都不许把服务带崩
            traceback.print_exc()
            self._send_json(500, {"detail": "stub 内部错误: %r" % (exc,)})

    def do_GET(self):
        if urlparse(self.path).path == "/api/intraday/stream":
            try:
                self._sse()
            except Exception:
                traceback.print_exc()
            return
        self._handle(EXACT_GET, REGEX_GET, lambda p: parse_qs(p.query))

    def _do_write(self, exact_table, regex_table):
        raw = self._read_body()
        text = raw.decode("utf-8", "replace")
        print("[stub] %s %s %s" % (self.command, self.path, text), flush=True)
        try:
            body = json.loads(text) if text.strip() else {}
        except ValueError:
            body = {}
        self._handle(exact_table, regex_table, lambda p: body, default={"status": "ok"})

    def do_POST(self):
        self._do_write(EXACT_POST, REGEX_POST)

    def do_PUT(self):
        self._do_write({}, [])

    def do_DELETE(self):
        self._do_write({}, REGEX_DELETE)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def default_data_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "stub_data"))


def main():
    parser = argparse.ArgumentParser(description="管理端本地开发桩（合成示例）")
    parser.add_argument("--port", type=int, default=3018, help="监听端口(默认 3018)")
    parser.add_argument("--data", default=default_data_dir(), help="快照数据目录")
    args = parser.parse_args()

    data_dir = os.path.abspath(args.data)
    if not os.path.isdir(data_dir):
        print("错误: 数据目录不存在: %s" % data_dir, flush=True)
        raise SystemExit(2)

    store = shapes.Store(data_dir)
    StubHandler.store = store
    print("数据目录: %s" % data_dir, flush=True)
    print("加载模型: %d 条(其中 export %d / rt %d / trades %d)"
          % (len(store.by_id), len(store.exports), len(store.rts), len(store.trades)), flush=True)
    print("监听端口: %d" % args.port, flush=True)

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), StubHandler)
    httpd.daemon_threads = True     # SSE 长连接线程不阻塞退出
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
