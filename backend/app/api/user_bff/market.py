'行情与榜单域: 分钟K/连板梯队/龙虎榜/席位/热门/板块/轮动/指数/宽度'
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import polars as pl
from fastapi import Query, Request, Response

logger = logging.getLogger(__name__)
from app.api.user_bff.common import (
    _data_dir,
    _instrument_names,
    _news_payload,
    router,
    unavailable,
)
from app.services import quant_swr

_SEAT_PROFILE_CACHE: dict = {"ts": 0.0, "data": None}


def _keep(value, cacheable: bool):
    if not cacheable:
        raise quant_swr.NotCacheable(value)
    return value


def _rotation_compute(repo, dd, force):
    from app.services.rotation import detect_rotation
    v = detect_rotation(repo, dd, force=force)
    return _keep(v, bool(v.get("available")))


def _sectors_compute(repo, dd, kind, force):
    from app.services.rotation import sector_ranking
    v = sector_ranking(repo, dd, kind=kind, force=force)
    return _keep(v, bool(v.get("available")))


def _breadth_compute(repo, _dd, force):
    from app.services.market_breadth import market_breadth, market_regime
    series = market_breadth(repo, 60, force=force)
    return _keep({"series": series, "regime": market_regime(repo, force=force)}, bool(series))


def _divergence_compute(repo, _dd, force):
    from app.services.divergence import divergence_ranking
    v = divergence_ranking(repo, 5, force=force)
    return _keep(v, v.get("median_ret") is not None)


def _hot_stocks_compute(_repo, dd, force):
    from app.api.news import hot_stocks_data
    v = hot_stocks_data(dd, 3, 15, force=force)
    return _keep(v, bool(v["items"]))


def _lhb_compute(_repo, dd, force):
    from app.api.lhb import lhb_items
    v = lhb_items(dd, 60, 0, "", "", force=force)
    return _keep(v, bool(v["items"]))


# key -> (TTL 秒, compute(repo, data_dir, force)); 顺序即预热顺序(最重的 hot_stocks 放最后)。
# key 只能是这里的常量(路由里 sectors 的 kind 先白名单再拼)。
_QUANT_SPECS = {
    "rotation": (300.0, _rotation_compute),
    "sectors:industry": (300.0, lambda repo, dd, force: _sectors_compute(repo, dd, "industry", force)),
    "sectors:concept": (300.0, lambda repo, dd, force: _sectors_compute(repo, dd, "concept", force)),
    "breadth": (300.0, _breadth_compute),
    "divergence": (300.0, _divergence_compute),
    "lhb": (300.0, _lhb_compute),
    "hot_stocks": (60.0, _hot_stocks_compute),
}


def _serve(response, key, repo, dd, fallback):
    """规范参数请求: 开关开走 SWR(带 X-Cache-Age 头), `QUANT_SWR=0` 走原路径 fallback。"""
    if not quant_swr.enabled():
        return fallback()
    ttl, fn = _QUANT_SPECS[key]
    value, age = quant_swr.get(key, lambda force: fn(repo, dd, force), ttl=ttl)
    if response is not None:
        response.headers["X-Cache-Age"] = str(int(age))
    return value


def warm_quant(app) -> int:
    """预热/心跳(逐个串行): 只重算已过期的 key, 返回实际重算的个数。单个失败仅跳过。"""
    repo = app.state.repo
    dd = Path(repo.store.data_dir)
    return sum(quant_swr.prewarm(key, lambda force, fn=fn: fn(repo, dd, force), ttl=ttl)
               for key, (ttl, fn) in _QUANT_SPECS.items())


def start_quant_prewarm(app, after=None) -> None:
    """后台线程预热; after(Event) 用来与快照预热错开(单 worker + 2.2GB 内存, 两个重活别叠加)。"""
    import threading

    def _run():
        if after is not None:
            after.wait(timeout=180)
        warm_quant(app)      # 单个 key 失败已在 quant_swr.prewarm 里记 warning; 这里不再吞, 线程异常会带 traceback 输出
        if quant_swr.heartbeat_enabled():
            quant_swr.run_heartbeat(lambda: warm_quant(app))   # 无人访问时也保持新鲜(失败不退出, 见 run_heartbeat)
    threading.Thread(target=_run, daemon=True).start()

_INDEX_CN = {
    "000001.SH": "上证指数", "399001.SZ": "深证成指", "399006.SZ": "创业板指",
    "000680.SH": "科创综指", "000688.SH": "科创50", "000300.SH": "沪深300",
    "000905.SH": "中证500", "399905.SZ": "中证500", "000016.SH": "上证50",
    "899050.BJ": "北证50", "000852.SH": "中证1000",
}


@router.get("/api/quant/stock_minute")
def quant_stock_minute(request: Request, code: str = Query(...),
                       date_s: str = Query("", alias="date")):
    """某标的某日分钟K(用户端成交页分时图): 返回 [{t:HH:MM, o,h,l,c}]。轻量只读本地。"""
    repo = request.app.state.repo
    td = None
    if date_s:
        try:
            td = date.fromisoformat(date_s)
        except ValueError:
            td = None
    if td is None:
        try:
            td = repo.latest_minute_date(code)
        except Exception:
            td = None
    # 无日期(标的从无分钟K)时用成交日兜底: 前端总会带 date, 这里防御
    if td is None and date_s:
        try:
            td = date.fromisoformat(date_s)
        except ValueError:
            td = None
    if td is None:
        return {"code": code, "date": date_s, "rows": []}
    from app.services import kline_sync
    try:
        # strict: 本地读失败且实时回退也拿不到时抛出, 不再回"0 根"冒充"这天没有分钟K"
        df = kline_sync.load_minute_with_fallback(repo, code, td, strict=True)   # 本地优先+实时回退
    except Exception as e:
        raise unavailable("分钟K读取失败, 请稍后重试") from e
    rows = []
    for r in (df.to_dicts() if df is not None and not df.is_empty() else []):
        ts = str(r.get("datetime") or r.get("time") or "")
        rows.append({"t": ts[11:16], "o": r.get("open"), "h": r.get("high"),
                     "l": r.get("low"), "c": r.get("close")})
    return {"code": code, "date": str(td), "rows": rows}


@router.get("/api/quant/news")
def quant_news(request: Request, as_of: str = Query(default=""),
               limit: int = Query(default=200)):
    return _news_payload(request, as_of, limit=limit)


@router.get("/api/quant/ladder")
def quant_ladder(request: Request, direction: str = Query(default="up")):
    """连板梯队(转调 screener.limit_ladder, 供用户前端 Bearer 访问)。"""
    from app.api.screener import limit_ladder
    try:
        return limit_ladder(request, as_of=None, direction=direction, ext_columns=None)
    except Exception as e:
        # 以前回 200 + error(异常原文, 英文): 统一改 503 + 中文原因(静默回退治理第3阶段)
        raise unavailable("连板梯队读取失败, 请稍后重试") from e


@router.get("/api/quant/lhb_review")
async def quant_lhb_review(request: Request, as_of: str = Query(default="")):
    """龙虎榜AI深度复盘(转调 lhb_review, 供用户前端 Bearer 访问)。情绪定性/游资风格/核心个股/明日推演。"""
    from app.services.lhb_review import generate_lhb_review
    try:
        return await generate_lhb_review(_data_dir(request), as_of or None)
    except Exception as e:
        raise unavailable("龙虎榜复盘生成失败, 请稍后重试") from e


@router.get("/api/quant/seat_profiles")
def quant_seat_profiles(request: Request):
    """游资席位画像(转调 seat_profile, 供用户前端 Bearer 访问)。1h缓存(扫全部席位缓存较重, 防单worker压力)。"""
    import time as _t
    now = _t.time()
    if _SEAT_PROFILE_CACHE["data"] is not None and now - _SEAT_PROFILE_CACHE["ts"] < 3600:
        return _SEAT_PROFILE_CACHE["data"]
    try:
        from app.services.seat_profile import build_profiles
        dd = Path(request.app.state.repo.store.data_dir)
        data = build_profiles(dd, request.app.state.repo)
    except Exception as e:
        raise unavailable("游资画像计算失败, 请稍后重试") from e     # 失败不进下面的缓存
    _SEAT_PROFILE_CACHE["ts"] = now
    _SEAT_PROFILE_CACHE["data"] = data
    return data


@router.get("/api/quant/lhb_seats")
def quant_lhb_seats(request: Request, code: str = Query(...), trade_date: str = Query(...)):
    """某股某日龙虎榜买卖席位明细+游资标识(转调 lhb_sync, 供用户前端 Bearer 访问)。"""
    from app.services.lhb_sync import fetch_lhb_seats
    try:
        return fetch_lhb_seats(str(_data_dir(request)), str(code), str(trade_date))
    except Exception as e:
        raise unavailable("席位明细读取失败, 请稍后重试") from e


@router.get("/api/quant/hot_stocks")
def quant_hot_stocks(request: Request, response: Response,
                     days: int = Query(default=3, ge=1, le=30)):
    """股票新闻热度榜(下放用户端, 转调 news.hot_stocks)。days=3 是页面规范参数, 走 SWR。"""
    from app.api.news import hot_stocks

    def original():
        return hot_stocks(request, days=days, limit=15)
    if days != 3:
        return original()
    return _serve(response, "hot_stocks", request.app.state.repo, _data_dir(request), original)


@router.get("/api/quant/market_lists")
def market_lists(request: Request):
    '涨跌分布 + 四榜(涨幅/跌幅/成交额/活跃换手)——市场看板下放用户端'
    try:
        from app.api.overview import market_overview
        data = market_overview(request, None) or {}
    except Exception as e:
        raise unavailable("行情榜单聚合失败, 请稍后重试") from e
    return {
        "as_of": str(data.get("as_of") or ""),
        "distribution": data.get("distribution") or [],
        "top_gainers": (data.get("top_gainers") or [])[:10],
        "top_losers": (data.get("top_losers") or [])[:10],
        "turnover_leaders": (data.get("turnover_leaders") or [])[:10],
        "active_leaders": (data.get("active_leaders") or [])[:10],
    }


@router.get("/api/quant/divergence")
def quant_divergence(request: Request, response: Response,
                     days: int = Query(default=5, ge=2, le=30)):
    """资金偏离度(CapMap): 个股vs市场中位超额×成交额, 找主力吸筹/出货。days=5 走 SWR。"""
    from app.services.divergence import divergence_ranking
    repo = request.app.state.repo
    try:
        if days != 5:
            return divergence_ranking(repo, days)
        return _serve(response, "divergence", repo, _data_dir(request),
                      lambda: divergence_ranking(repo, days))
    except Exception as e:
        raise unavailable("资金背离查询失败, 请稍后重试") from e


@router.get("/api/quant/breadth")
def quant_breadth(request: Request, response: Response,
                  days: int = Query(default=60, ge=5, le=250)):
    """市场宽度(CapMap移植): 涨跌家数/涨跌停/ADL/中位涨跌 + regime判定。days=60 走 SWR。"""
    from app.services.market_breadth import market_breadth, market_regime
    repo = request.app.state.repo

    def original():
        return {"series": market_breadth(repo, days), "regime": market_regime(repo)}
    if days != 60:
        return original()
    return _serve(response, "breadth", repo, _data_dir(request), original)


@router.get("/api/quant/calendar")
def quant_calendar(request: Request):
    """交易日历: 今日是否交易日/时段/下一交易日/年内休市表。"""
    from app.services.trade_calendar import calendar_info
    return calendar_info(_data_dir(request))


@router.get("/api/quant/sectors")
def quant_sectors(request: Request, response: Response, kind: str = Query(default="industry")):
    """板块涨幅排行(概念/行业分析下放): kind=industry|concept。两者都走 SWR。"""
    from app.services.rotation import sector_ranking
    repo, dd = request.app.state.repo, _data_dir(request)

    def original():
        return sector_ranking(repo, dd, kind=kind)
    if kind not in ("industry", "concept"):       # 白名单后才拼 key, 任意字符串不进缓存
        return original()
    return _serve(response, f"sectors:{kind}", repo, dd, original)


@router.get("/api/quant/sector_detail")
def quant_sector_detail(request: Request, kind: str = Query(default="industry"),
                        sector: str = Query(...), limit: int = Query(default=60, ge=1, le=300)):
    """板块下钻: 指定板块的成分股今日涨跌, 按涨幅降序(领涨在前)。"""
    from app.services.rotation import _latest_pct_rows, _sector_map
    repo = request.app.state.repo
    try:
        # strict: 板块表文件存在但读不出来时抛出 —— 否则会被下面当成"板块表未同步"
        smap = _sector_map(_data_dir(request), kind, strict=True)
    except Exception as e:
        raise unavailable("板块表读取失败, 请稍后重试") from e
    if smap.is_empty():
        return {"available": False, "kind": kind, "sector": sector,
                "hint": "板块表未同步", "stocks": []}
    codes = smap.filter(pl.col("sector") == sector)["symbol"].unique().to_list()
    if not codes:
        return {"available": True, "kind": kind, "sector": sector, "count": 0, "stocks": []}
    try:
        want = set(codes)
        rows = [(r[0], r[3], r[2]) for r in _latest_pct_rows(repo, _data_dir(request))
                if r[4] == 1 and r[0] in want]
    except Exception as e:
        raise unavailable("板块成分股行情查询失败, 请稍后重试") from e
    names = _instrument_names(request, codes)
    stocks = [{"symbol": r[0], "name": names.get(r[0], ""),
               "chg": round(float(r[1]), 2), "close": round(float(r[2]), 2)}
              for r in rows]
    stocks.sort(key=lambda x: -x["chg"])
    return {"available": True, "kind": kind, "sector": sector,
            "count": len(stocks), "stocks": stocks[:limit]}


@router.get("/api/quant/rotation")
def quant_rotation(request: Request, response: Response):
    """行业两日涨幅排名变化。走 SWR。"""
    from app.services.rotation import detect_rotation
    repo, dd = request.app.state.repo, _data_dir(request)
    return _serve(response, "rotation", repo, dd, lambda: detect_rotation(repo, dd))


@router.get("/api/quant/indices")
def quant_indices(request: Request, symbols: str = Query(default="")):
    """核心指数行情(用户端市场页顶部指数条)。

    交易时段: 多源实时(必盈→腾讯→新浪→东财自动降级)。
    非交易时段/全部失败: 回退指数日线表。
    """
    from app.services.index_sources import index_realtime
    from app.services.intraday_signal import in_trading_window

    if in_trading_window():
        rt, src = index_realtime()
        if rt:
            return {"rows": rt[:8], "count": len(rt), "source": src}

    # 盘后/回退: 指数日线表(必盈 hsindex 同步)
    from app.api.intraday import _fallback_index_quotes_from_daily
    rows = _fallback_index_quotes_from_daily(request, None)
    out = []
    for row in rows:
        sym = str(row.get("symbol", ""))
        if "." not in sym:
            continue
        cn = _INDEX_CN.get(sym)
        if not cn:
            continue
        row["name"] = row.get("name") or cn
        out.append(row)
    order = {s.split(".")[0]: i for i, s in enumerate(_INDEX_CN)}
    out.sort(key=lambda r: order.get(str(r.get("symbol", "")).split(".")[0], 99))

    if not out:
        from app.services.index_sources import INDEX_MAP, index_history
        df, _src = index_history(list(INDEX_MAP), days=5)
        if not df.is_empty():
            latest = df.sort("date").group_by("symbol").last()
            for r in latest.to_dicts():
                sym = r["symbol"]
                out.append({"symbol": sym, "name": INDEX_MAP[sym][0],
                            "last_price": r.get("close"), "change_pct": None,
                            "date": str(r.get("date"))})
            order2 = {s: i for i, s in enumerate(INDEX_MAP)}
            out.sort(key=lambda r: order2.get(r.get("symbol", ""), 99))
    return {"rows": out[:8], "count": len(out), "source": "index_daily"}


@router.get("/api/quant/lhb")
def quant_lhb(request: Request, response: Response, limit: int = Query(default=60, ge=1, le=200),
              search: str = Query(default="")):
    """龙虎榜(转调 lhb.list_lhb, 供用户前端 Bearer 访问)。limit=60 且无搜索词是页面规范参数, 走 SWR。"""
    from app.api.lhb import list_lhb

    def original():
        return list_lhb(request, limit=limit, offset=0, search=search, trade_date="")
    if limit != 60 or search.strip():
        return original()
    return _serve(response, "lhb", request.app.state.repo, _data_dir(request), original)
