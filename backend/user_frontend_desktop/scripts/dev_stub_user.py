#!/usr/bin/env python3
'桌面端本地开发桩'

import argparse
import json
import os
import random
import sys
import traceback
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stub_data")


MARKET_SNAPSHOT_NOTE = "合成市场示例，仅用于本地开发"
USER_STUB_NOTE = "合成账户、持仓和模型示例，仅用于本地开发"
LHB_DRILL_STUB_NOTE = "合成龙虎榜、席位和复盘示例，仅用于本地开发"


class NotFound(Exception):
    """约定式 404, 携带给前端看的中文说明。"""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


# ---------------------------------------------------------------------------
# 数据装载
# ---------------------------------------------------------------------------

class Store:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._cache = {}

    def raw(self, name):
        """读一份快照。`_README` 只是给人看的说明, 不属于接口契约, serve 时剥掉。"""
        if name not in self._cache:
            path = os.path.join(self.data_dir, name)
            if not os.path.isfile(path):
                raise NotFound("桩数据缺失: %s" % name)
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                obj.pop("_README", None)
            self._cache[name] = obj
        return self._cache[name]


def mark(payload, origin, note):
    """给响应打来源标记。浅拷贝, 不污染缓存里的原对象。"""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    out["_stub"] = {"origin": origin, "note": note}
    return out


# ---------------------------------------------------------------------------
# 账户载荷: 别名字段按**后端同一套规则**派生, 不在 JSON 里写第二份
# ---------------------------------------------------------------------------

def build_trading_account(raw):
    '派生 common.py::_account_payload 里那些别名/切分字段'
    acct = dict(raw)
    positions = acct.get("positions", [])
    deals = acct.get("deals", [])
    today = date.today().isoformat()
    acct["holdings"] = positions
    acct["trades"] = deals
    acct["delivery_records"] = deals
    acct["today_deals"] = [d for d in deals if str(d.get("date", "")) == today]
    acct["history_deals"] = [d for d in deals if str(d.get("date", "")) != today]
    return acct


def front_snapshot(store, query):
    """/api/front/snapshot —— snapshot.py::_snapshot_payload 的形状。

    将合成的市场和账户示例组装成快照响应。
    """
    pub = store.raw("front_public_snapshot.json")
    user = store.raw("front_snapshot_user.json")
    as_of = (query.get("as_of") or [""])[0]
    payload = {
        "trading_account": build_trading_account(user["trading_account"]),
        "frontend_profile": user["frontend_profile"],
        "followed_model": user["followed_model"],
        "subscriptions": user["subscriptions"],
        "jobs": pub["jobs"],
        "logs": user["logs"],
        # as_of 回放: 桩没有按日回放的实现, 选了历史日期就如实标成 current,
        # 用的是后端同一套 history_notice 契约(snapshot.py::_snapshot_payload),
        # 不冒充那天的数据。
        "history_notice": (
            {
                "as_of": as_of,
                "message": "开发桩不支持按历史日期回放, 显示的是快照里的当前值。",
                "current_scope_blocks": [
                    "trading_account", "market_sentiment", "market_breadth",
                    "strategy_models", "jobs", "logs", "news", "recommendations",
                ],
            }
            if as_of and as_of != date.today().isoformat()
            else {}
        ),
        "news": pub["news"],
        "recommendations": user["recommendations"],
        "strategy_models": user["strategy_models"],
        "market_sentiment": pub["market_sentiment"],
        "market_breadth": pub["market_breadth"],
        "as_of": as_of or pub.get("as_of", ""),
        "app_version": pub.get("app_version", ""),
        "status_payload": pub.get("status_payload", {}),
        "model_readiness": user["model_readiness"],
    }
    return mark(
        payload,
        "stub_data/front_snapshot_user.json + front_public_snapshot.json",
        USER_STUB_NOTE + "; 新闻/情绪/大盘宽度为 " + MARKET_SNAPSHOT_NOTE,
    )


def front_public_snapshot(store, query):
    del query
    return mark(
        store.raw("front_public_snapshot.json"),
        "stub_data/front_public_snapshot.json",
        MARKET_SNAPSHOT_NOTE,
    )


def front_session(store, query):
    """未登录也回 200(真后端就是故意做成公开端点), 这里固定回一个示例用户。"""
    del store, query
    return {"username": "示例用户", "authenticated": True,
            "_stub": {"origin": "dev_stub_user.py", "note": "固定示例身份, 不做真实鉴权"}}


def front_model_actions(store, query):
    """model_id 传了也只有这一个示例模型 —— 传别的就如实回空, 不拿它冒充。"""
    data = store.raw("front_model_actions.json")
    want = (query.get("model_id") or [""])[0].strip()
    if want and want != data.get("model_id"):
        return mark({"model_id": "", "model_name": "", "items": []},
                    "dev_stub_user.py", "桩里只有 %s 这一个示例模型" % data.get("model_id"))
    return mark(data, "stub_data/front_model_actions.json", USER_STUB_NOTE)


def quant_trading_account(store, query):
    del query
    return mark(
        build_trading_account(store.raw("front_snapshot_user.json")["trading_account"]),
        "stub_data/front_snapshot_user.json",
        USER_STUB_NOTE,
    )


def quant_news(store, query):
    """真后端 /api/quant/news 走 _news_payload; 公开快照里的 news 块是同一份形状。"""
    news = store.raw("front_public_snapshot.json")["news"]
    limit = (query.get("limit") or ["200"])[0]
    try:
        n = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        n = 200
    out = dict(news)
    out["items"] = list(news.get("items", []))[:n]
    return mark(out, "stub_data/front_public_snapshot.json[news]", MARKET_SNAPSHOT_NOTE)


def quant_calendar(store, query):
    '交易日历'
    del store, query
    today = date.today()
    nxt = today + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    now = datetime.now().time()
    is_trading_day = today.weekday() < 5
    return {
        "today": today.isoformat(),
        "is_trading_day": is_trading_day,
        "is_trading_time": bool(
            is_trading_day
            and (now.strftime("%H:%M") >= "09:30" and now.strftime("%H:%M") <= "15:00")
        ),
        "is_auction_time": False,
        "next_trading_day": nxt.isoformat(),
        "holidays_year": [],
        "custom_overrides": {},
        "coverage_warning": "桩: 只按周一~周五判交易日, 未加载法定休市表",
        "_stub": {"origin": "dev_stub_user.py(现算)",
                  "note": "日期随真实当天走; 不含法定节假日"},
    }


# ---------------------------------------------------------------------------
# 分钟K合成序列
# ---------------------------------------------------------------------------

# 桩只有这一天的分钟K。真后端在"请求日没有分钟K"时会回退到 latest_minute_date(code)
# 并在响应里回**实际**日期(market.py::quant_stock_minute), 桩照这个行为做:
# 无论前端请求哪天都回这一天, 让前端"显示返回的 date 而不是请求的 date"这条被真的测到。
MINUTE_STUB_DATE = "2025-06-05"
MINUTE_STUB_NOTE = (
    "分钟K为**确定性伪随机生成**的示例序列(种子=代码), 不是任何真实行情; "
    "基准价取占位账户里该标的的现价, 只为让数量级和持仓/成交对得上"
)


def _minute_grid():

    out = []
    for start, count in ((9 * 60 + 31, 120), (13 * 60 + 1, 120)):
        for i in range(count):
            out.append("%02d:%02d" % divmod(start + i, 60))
    return out


def _minute_base_price(store, code):
    '基准价只从占位账户里取(现价优先, 否则该标的的成交价); 取不到就返回 None'
    acct = store.raw("front_snapshot_user.json")["trading_account"]
    for p in acct.get("positions", []):
        if p.get("code") == code:
            v = p.get("last_price") or p.get("cost_price")
            return float(v) if v else None
    for d in acct.get("deals", []):
        if d.get("code") == code:
            v = d.get("price")
            return float(v) if v else None
    return None


def quant_stock_minute(store, query):
    '/api/quant/stock_minute'
    code = (query.get("code") or [""])[0].strip()
    req_date = (query.get("date") or [""])[0].strip()
    base = _minute_base_price(store, code)
    if not code or base is None:
        # 真后端拿不到日期时回的就是 {"code":..., "date": 请求日, "rows": []}
        return mark(
            {"code": code, "date": req_date, "rows": []},
            "dev_stub_user.py",
            "桩没有 %s 的分钟K(只覆盖占位账户里出现过的标的)" % (code or "(未传 code)"),
        )
    rnd = random.Random("minute:%s:%s" % (code, MINUTE_STUB_DATE))
    rows = []
    px = base
    for t in _minute_grid():
        o = px
        px = max(0.01, o + base * rnd.uniform(-0.0016, 0.0016))
        hi = max(o, px) + base * rnd.uniform(0, 0.0006)
        lo = max(0.01, min(o, px) - base * rnd.uniform(0, 0.0006))
        rows.append({"t": t, "o": round(o, 2), "h": round(hi, 2),
                     "l": round(lo, 2), "c": round(px, 2)})
    return mark({"code": code, "date": MINUTE_STUB_DATE, "rows": rows},
                "dev_stub_user.py(生成)", MINUTE_STUB_NOTE)


def snapshot_file(name):
    """把一份快照文件原样回出去的通用 handler(市场板块全部走这条)。"""

    def handler(store, query):
        del query
        return mark(store.raw(name), "stub_data/" + name, MARKET_SNAPSHOT_NOTE)

    return handler


def quant_sectors(store, query):
    kind = (query.get("kind") or ["industry"])[0]
    name = "quant_sectors_concept.json" if kind == "concept" else "quant_sectors_industry.json"
    return mark(store.raw(name), "stub_data/" + name, MARKET_SNAPSHOT_NOTE)


# ---------------------------------------------------------------------------
# 龙虎榜下钻三端点(阶段2 新增)
# ---------------------------------------------------------------------------

def quant_lhb_seats(store, query):
    '/api/quant/lhb_seats'
    code = (query.get("code") or [""])[0].strip()[:6]
    trade_date = (query.get("trade_date") or [""])[0].strip()[:10]
    data = store.raw("quant_lhb_seats.json")
    hit = data.get("%s_%s" % (trade_date, code))
    if not isinstance(hit, dict):
        return mark({"code": code, "date": trade_date, "buy": [], "sell": []},
                    "dev_stub_user.py",
                    "桩没有 %s(%s) 的席位明细 —— 空态本身是真后端也会出现的情况"
                    % (code or "(未传 code)", trade_date or "(未传 trade_date)"))
    return mark(hit, "stub_data/quant_lhb_seats.json", LHB_DRILL_STUB_NOTE)


def quant_lhb_review(store, query):
    """/api/quant/lhb_review —— lhb_review.py::generate_lhb_review 的形状 {date,review,summary}。"""
    del query
    return mark(store.raw("quant_lhb_review.json"),
                "stub_data/quant_lhb_review.json", LHB_DRILL_STUB_NOTE)


def quant_seat_profiles(store, query):
    '/api/quant/seat_profiles'
    del query
    raw = store.raw("quant_lhb_seats.json")
    next_ret = raw.get("_next_ret") or {}
    agg = {}
    for key, d in raw.items():
        if key.startswith("_") or not isinstance(d, dict):
            continue
        nret = next_ret.get(key)
        for side in ("buy", "sell"):
            for row in d.get(side, []):
                dept = row.get("dept", "")
                if not dept:
                    continue
                a = agg.setdefault(dept, {"appearances": 0, "buy_amount": 0.0, "net": 0.0,
                                          "next_rets": [], "stocks": set(), "tag": ""})
                a["tag"] = row.get("tag", "")
                if side == "buy":
                    a["appearances"] += 1
                    a["buy_amount"] += float(row.get("buy", 0) or 0)
                    a["stocks"].add(d.get("code", ""))
                    if nret is not None:
                        a["next_rets"].append(float(nret))
                a["net"] += float(row.get("net", 0) or 0)
    profiles = []
    for dept, a in agg.items():
        rets = a["next_rets"]
        profiles.append({
            "dept": dept, "tag": a["tag"], "appearances": a["appearances"],
            "buy_amount_yi": round(a["buy_amount"] / 1e8, 2),
            "net_yi": round(a["net"] / 1e8, 2),
            "stocks": len(a["stocks"]),
            "avg_next_ret": round(sum(rets) / len(rets), 2) if rets else None,
            "win_rate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1) if rets else None,
            "samples": len(rets),
        })
    profiles.sort(key=lambda x: -x["appearances"])
    return mark({"profiles": profiles[:100], "total_depts": len(profiles)},
                "dev_stub_user.py(按 build_profiles 规则派生自 stub_data/quant_lhb_seats.json)",
                LHB_DRILL_STUB_NOTE)


def health(store, query):
    del store, query
    return {"status": "ok", "version": "stub", "mode": "user-desktop-stub"}


# ---------------------------------------------------------------------------
# 路由表 —— 没列在这里的 GET 一律 404, 不给"看起来能用"的空对象
# ---------------------------------------------------------------------------

EXACT_GET = {
    "/health": health,
    "/api/front/snapshot": front_snapshot,
    "/api/front/public_snapshot": front_public_snapshot,
    "/api/front/session": front_session,
    "/api/front/model_actions": front_model_actions,
    "/api/quant/trading_account": quant_trading_account,
    "/api/quant/news": quant_news,
    "/api/quant/calendar": quant_calendar,
    "/api/quant/stock_minute": quant_stock_minute,
    "/api/quant/breadth": snapshot_file("quant_breadth.json"),
    "/api/quant/ladder": snapshot_file("quant_ladder.json"),
    "/api/quant/lhb": snapshot_file("quant_lhb.json"),
    "/api/quant/market_lists": snapshot_file("quant_market_lists.json"),
    "/api/quant/rotation": snapshot_file("quant_rotation.json"),
    "/api/quant/divergence": snapshot_file("quant_divergence.json"),
    "/api/quant/hot_stocks": snapshot_file("quant_hot_stocks.json"),
    "/api/quant/indices": snapshot_file("quant_indices.json"),
    "/api/quant/sectors": quant_sectors,
    "/api/quant/lhb_seats": quant_lhb_seats,
    "/api/quant/lhb_review": quant_lhb_review,
    "/api/quant/seat_profiles": quant_seat_profiles,
}


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dev_stub_user"
    store = None      # 由 main 注入

    def log_message(self, fmt, *args):
        pass          # 关掉默认 stderr 日志, 换成下面的一行式访问日志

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

    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            fn = EXACT_GET.get(parsed.path)
            if fn is None:
                raise NotFound("桩未实现: %s" % parsed.path)
            self._send_json(200, fn(self.store, parse_qs(parsed.query)))
        except NotFound as exc:
            self._send_json(404, {"detail": exc.detail})
        except Exception as exc:                      # 任何异常都不许把服务带崩
            traceback.print_exc()
            self._send_json(500, {"detail": "桩内部错误: %r" % (exc,)})

    def _refuse_write(self):
        """写操作一律 501。

        开发桩对写请求返回明确的失败状态。
        """
        self._send_json(501, {"detail": "开发桩不支持写操作(%s %s)"
                                        % (self.command, urlparse(self.path).path)})

    # 方法名由 BaseHTTPRequestHandler 按 do_<HTTP方法> 固定查找, 不能改成小写
    do_POST = _refuse_write  # noqa: N815
    do_PUT = _refuse_write  # noqa: N815
    do_DELETE = _refuse_write  # noqa: N815
    do_PATCH = _refuse_write  # noqa: N815


def main():
    parser = argparse.ArgumentParser(description="桌面版用户前端开发桩(真实接口形状 → 本地 HTTP)")
    parser.add_argument("--port", type=int, default=3019, help="监听端口(默认 3019)")
    parser.add_argument("--data", default=DATA_DIR, help="桩数据目录")
    args = parser.parse_args()

    data_dir = os.path.abspath(args.data)
    if not os.path.isdir(data_dir):
        print("错误: 桩数据目录不存在: %s" % data_dir, flush=True)
        raise SystemExit(2)

    StubHandler.store = Store(data_dir)
    files = sorted(f for f in os.listdir(data_dir) if f.endswith(".json"))
    print("数据目录: %s" % data_dir, flush=True)
    print("快照文件: %d 份(%s)" % (len(files), ", ".join(files)), flush=True)
    print("已实现 GET: %d 条" % len(EXACT_GET), flush=True)
    print("监听端口: %d" % args.port, flush=True)

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), StubHandler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
