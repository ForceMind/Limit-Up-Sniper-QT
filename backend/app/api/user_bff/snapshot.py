'快照聚合域: 前端一次拿全的 snapshot/public_snapshot/daily_review 及各板块载荷'
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from fastapi import HTTPException, Query, Request

logger = logging.getLogger(__name__)
from app.api.user_bff.common import (
    _account_payload,
    _data_dir,
    _instrument_names,
    _last_prices,
    _news_payload,
    _recommendations_payload,
    collect_block,
    front_profile,
    front_subscriptions,
    router,
)

_HISTORY_UNAVAILABLE_LABEL = "该板块暂不支持按历史日期回放, 显示的是当前值"
SNAPSHOT_AS_OF_MAX_AGE_DAYS = 730   # 快照可回看的最久日期(约两年, 覆盖前端日期选择器实际用法)
_LOG_JOB_BY_CATEGORY = {
    "新闻": "news_fetch", "AI分析": "ai_analysis", "数据同步": "market_sync",
    "模型": "trade_cycle", "盘中信号": "trade_cycle", "龙虎榜/盘口": "lhb_sync",
}


def _app_version() -> str:

    try:
        from app import __version__
        return __version__
    except Exception:
        return ""


def _portfolio_payload(m, data_dir, request=None, prices=None) -> dict | None:
    '**任何交易模型**的持仓展示数据: 持仓网格 + 今日买卖摘要'
    if data_dir is None:
        return None
    from app.services.quant_models import is_external_rebalance_model
    if not (Path(data_dir) / "paper" / f"model_{m.id}.json").exists():
        return None            # 没账户 = 还没运作过, 不是"没有持仓概念"
    # 以下读失败就抛(由 _model_to_front 的 collect_block 标到该模型的 degraded_blocks):
    # 以前回 None, 与"没账户"无法区分
    from datetime import date as _date

    from app.services.control_store import account_trades
    from app.services.paper_account import PaperAccount
    acc = PaperAccount(Path(data_dir), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    codes = list(acc.state.get("positions", {}).keys())
    # prices 由 _model_to_front 一次查好传进来(避免与 live_metrics 重复查价)
    lp = prices if prices is not None else (
        _last_prices(request, codes) if request is not None else {})
    names = _instrument_names(request, codes) if request is not None else {}
    snap = acc.snapshot(lp)
    today = _date.today().isoformat()


    from app.services.trade_reversal import excluded_trade_ids
    _all_acc_trades = account_trades(data_dir, acc)
    _excluded = excluded_trade_ids(_all_acc_trades)
    today_trades = [
        {"side": t.get("side"), "code": t.get("code"),
         "name": t.get("name") or names.get(t.get("code", ""), ""),
         "price": t.get("price"), "reason": t.get("reason") or ""}
        for t in _all_acc_trades
        if t.get("date") == today
        and str(t.get("source_action_id") or "") not in _excluded]
    positions = sorted(snap.get("positions", []),
                       key=lambda p: -(p.get("market_value") or 0))
    return {
        "as_of": today,
        # 组合(NN, 目标权重调仓) vs 持仓(其他模型, 逐笔买卖) —— 前端据此换文案
        "kind": "portfolio" if is_external_rebalance_model(m) else "holdings",
        "n_positions": len(positions),
        "total_asset": snap.get("total_asset"),
        "total_pnl_pct": snap.get("total_pnl_pct"),
        "cash": snap.get("cash"),
        "positions": [
            {"code": p.get("code"),
             "name": p.get("name") or names.get(p.get("code", ""), p.get("code")),
             "last_price": p.get("last_price"), "pnl_pct": p.get("pnl_pct"),
             "market_value": p.get("market_value"),


             "price_source": p.get("price_source"), "priced": p.get("priced")}
            for p in positions],
        "today_buys": [t for t in today_trades if t["side"] == "BUY"],
        "today_sells": [t for t in today_trades if t["side"] == "SELL"],
    }


def _live_metrics_payload(m, data_dir, request=None, prices=None) -> dict | None:

    if data_dir is None:
        return None
    import json as _json

    from app.services.live_metrics import compute
    codes: list[str] = []
    fp = Path(data_dir) / "paper" / f"model_{m.id}.json"
    if fp.exists():
        codes = list((_json.loads(fp.read_text(encoding="utf-8"))
                      .get("positions") or {}).keys())
    # prices 由 _model_to_front 一次查好传进来(与 portfolio 共用, 避免重复查价)
    lp = prices if prices is not None else (
        _last_prices(request, codes) if (request is not None and codes) else {})
    res = compute(data_dir, m, lp)
    return res if res.get("has_live") else None


def _model_position_prices(m, data_dir, request=None) -> dict[str, float]:
    '该模型持仓的最新价'
    if data_dir is None or request is None:
        return {}
    import json as _json
    fp = Path(data_dir) / "paper" / f"model_{m.id}.json"
    if not fp.exists():
        return {}
    codes = list((_json.loads(fp.read_text(encoding="utf-8"))   # 读失败就抛(collect_block 标降级)
                  .get("positions") or {}).keys())
    return _last_prices(request, codes) if codes else {}


def _model_to_front(m, data_dir=None, request=None) -> dict:

    has_track_record = False
    if data_dir is not None:
        p = Path(data_dir) / "model_actions" / f"{m.id}.jsonl"
        has_track_record = p.exists() and p.stat().st_size > 0


    degraded: list[dict] = []
    _lp = collect_block(degraded, "prices", "持仓最新价查询失败",   # 一次查价, 下面两处共用
                        _model_position_prices, m, data_dir, request, default={})
    return {

        "portfolio": collect_block(degraded, "portfolio", "模型持仓读取失败",
                                   _portfolio_payload, m, data_dir, request, _lp),

        "live_metrics": collect_block(degraded, "live_metrics", "实盘指标计算失败",
                                      _live_metrics_payload, m, data_dir, request, _lp),
        "degraded_blocks": degraded,
        "id": m.id,
        "name": m.name,
        "source": m.source,
        "listed": m.listed,
        "listed_at": m.listed_at,
        "quality": {


            "can_bind_paper": bool(m.listed),
            "status": ("verified" if has_track_record else "listed") if m.listed else "unverified",
            "has_track_record": has_track_record,

            "backtest_note": ((m.lineage or {}).get("multiseed") or {}).get("positive", ""),
        },
        "params": {
            "account_initial_cash": m.initial_capital,
            "strategy_id": m.genome.strategy_id,
            "holding_days": m.genome.holding_days,
            "max_positions": m.genome.max_positions,
            # 旧产品参数别名(策略卡文案读取)
            "paper_position_value": round(m.initial_capital / max(m.genome.max_positions, 1), 2),
            "stop_loss_pct": round((m.genome.stop_loss or 0) * 100, 2),
            "take_profit_pct": round(float((m.genome.params or {}).get("take_profit", 0) or 0) * 100, 2),
        },
        "metrics": {
            "sharpe": m.metrics.sharpe,
            "total_return": m.metrics.total_return,
            "annual_return": m.metrics.annual_return,
            "max_drawdown": m.metrics.max_drawdown,
            "win_rate": m.metrics.win_rate,
            "n_trades": m.metrics.n_trades,
            "dsr": m.metrics.dsr,
            # dsr 单独一个数说不清事: 0.0 可能是"没算过", 也可能是"算过、被试验次数
            # 打折打穿"。三态位一起透传, 消费端才有可能不撒谎(True/False/None=未知,
            # 见 quant_models.ModelMetrics.dsr_evaluated)。
            "dsr_evaluated": m.metrics.dsr_evaluated,
            "pbo": m.metrics.pbo,
        },
        # 平铺字段(Vue 用户端读 model.xxx, 不读 model.metrics.xxx)
        "sharpe": m.metrics.sharpe,
        "total_return": m.metrics.total_return,
        # Vue 的 pct() 直接拼"%", 平铺胜率给百分数(0.4375→43.75)
        "win_rate": round((m.metrics.win_rate or 0) * 100, 2),
        "n_trades": m.metrics.n_trades,
        "closed_trades": m.metrics.n_trades,
        "max_drawdown": m.metrics.max_drawdown,
        "initial_capital": m.initial_capital,
        "window": m.window,
        # 旧产品字段别名(Vue 策略卡直接读这些名字, 缺了全显示 0)
        "objective": m.metrics.sharpe or m.metrics.total_return,
        "return_pct": round((m.metrics.total_return or 0) * 100, 2),
        "max_drawdown_pct": round((m.metrics.max_drawdown or 0) * 100, 2),
        "generated_at": m.listed_at,
    }


def _strategy_models_payload(request: Request) -> dict:
    from app.services.model_runner import user_follow
    from app.services.quant_models import ModelStore

    store = ModelStore(_data_dir(request))
    listed = [m for m in store.list() if m.listed]
    items = [_model_to_front(m, _data_dir(request), request) for m in listed]
    active = None
    username = getattr(request.state, "frontend_username", "")
    if username:
        info = user_follow(_data_dir(request), username)
        if info:
            hit = next((it for it in items if it["id"] == info.get("model_id")), None)
            if hit:
                active = hit
    return {"active": active, "items": items}


def is_history_view(as_of: str) -> bool:
    """选了**过去某一天**(而不是今天/不选)。空串与今天都算"当下视图"。"""
    return bool(as_of) and as_of != date.today().isoformat()


def _mark_current(payload: dict | None) -> dict:
    """给"其实是当下口径"的板块打标记(浅拷贝, 不改缓存里的原对象)。取数失败的块(None)
    原样返回 None —— 标成"当前值"会让它看起来像拿到了数据。"""
    if payload is None:
        return None
    out = dict(payload)
    out["data_scope"] = "current"
    out["data_scope_note"] = _HISTORY_UNAVAILABLE_LABEL
    return out


def _compute_snapshot_global(app, as_of: str) -> dict:
    """真正的重算(慢): 读新闻表+跑策略+市场宽度。仅需 app(payload 构建器只读 app.state,
    不碰用户态) —— 后台刷新线程/预热用 shim request(app 常驻, 请求对象不跨线程)。"""
    from types import SimpleNamespace
    req = SimpleNamespace(app=app, state=SimpleNamespace(frontend_username=""))
    degraded: list[dict] = []
    recs = collect_block(degraded, "recommendations", "盘中信号读取失败",
                         _recommendations_payload, req, as_of)
    _hist = is_history_view(as_of)
    news = _news_payload(req, as_of)
    if _hist and recs is not None:


        news["data_scope"] = "as_of"
        recs["data_scope"] = "as_of"
    # 以下三块没有按日回放的实现: 情绪与宽度是"此刻"的市场, 模型指标是"此刻"的业绩
    _sent = collect_block(degraded, "market_sentiment", "市场情绪计算失败",
                          _market_sentiment_payload, req)
    _breadth = collect_block(degraded, "market_breadth", "大盘宽度读取失败",
                             _market_breadth_snapshot, req)
    _models = _strategy_models_payload(req)
    return {
        "news": news,
        "recommendations": recs,
        "strategy_models": _mark_current(_models) if _hist else _models,
        # 市场情绪/大盘概况(移动端"情绪雷达/大盘概况"契约)。取数失败置 None + 记入降级列表,
        # 不拖垮快照, 也不编值(情绪曾兜底"中性 50")。
        "market_sentiment": _mark_current(_sent) if _hist else _sent,
        "market_breadth": _mark_current(_breadth) if _hist else _breadth,
        # 内部键: 随 SWR 缓存一起存, 由 _snapshot_payload/_public_projection 汇入顶层
        # degraded_blocks; 不直接出现在响应里
        "_degraded": degraded,
    }


def validate_snapshot_as_of(as_of: str) -> str:
    '校验快照 as_of, 非法直接 400'
    if not as_of:
        return ""
    try:
        d = date.fromisoformat(as_of)          # 只认严格 YYYY-MM-DD
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="as_of 格式不合法, 应为 YYYY-MM-DD") from None
    today = date.today()
    if d > today:
        raise HTTPException(status_code=400, detail="as_of 不能是未来日期")
    if (today - d).days > SNAPSHOT_AS_OF_MAX_AGE_DAYS:
        raise HTTPException(status_code=400,
                            detail=f"as_of 超出可回看范围(最多 {SNAPSHOT_AS_OF_MAX_AGE_DAYS} 天)")
    return d.isoformat()


def _snapshot_global(request: Request, as_of: str = "") -> dict:
    """快照全局(非用户态)重活部分: 委托 services/front_snapshot 的通用 SWR 缓存,
    compute 用闭包绑好 app+as_of 注入(缓存机制不知业务, 梳理P2 下沉)。"""
    from app.services import front_snapshot
    as_of = validate_snapshot_as_of(as_of)
    key = as_of or date.today().isoformat()
    app = request.app
    try:
        return front_snapshot.get_or_stale(key, lambda: _compute_snapshot_global(app, as_of))
    except front_snapshot.SnapshotBusy as e:
        raise HTTPException(status_code=503, detail=str(e)) from None


def warm_snapshot(app) -> None:

    from app.services import front_snapshot
    key = date.today().isoformat()
    front_snapshot.prewarm(key, lambda: _compute_snapshot_global(app, ""))


def _market_sentiment_payload(request: Request) -> dict:
    '市场情绪(移动端"情绪"): regime + 5日中位涨跌/涨跌比 → {score, label}'
    from app.services.market_breadth import market_regime
    reg = market_regime(request.app.state.repo)
    regime = reg.get("regime") or "unknown"
    label, score = {"strong": ("强势", 75), "weak": ("弱势", 30),
                    "neutral": ("中性", 50)}.get(regime, ("未知", None))
    return {"label": label, "score": score, "regime": regime,
            "up_down_ratio_5d": reg.get("up_down_ratio_5d")}


def _market_breadth_snapshot(request: Request) -> dict:
    '大盘概况(移动端): 涨跌家数/涨跌停/强度'
    # ① 盘中实时(与后台一致)
    try:
        from app.services.market_snapshot import realtime_breadth
        rt = realtime_breadth()
    except Exception:
        rt = None
    if rt and (rt.get("total") or 0) > 0:
        from app.services.trade_calendar import cn_now
        today = cn_now().date().isoformat()
        total = rt["total"] or 0
        up = rt.get("up", 0) or 0
        # 涨停口径对齐后台(市场总览/四榜/连板梯队): 优先 ztgc 必盈真封板,
        # 快照 pc 近似兜底 —— 否则用户端涨停(pc近似)与后台(ztgc真封板)对不上。
        limit_up = rt.get("limit_up", 0)
        try:
            from app.services.market_snapshot import ztgc_ladder
            _zl = ztgc_ladder(today)
            if _zl and _zl.get("count") is not None:
                limit_up = _zl["count"]
        except Exception:
            pass
        return {"as_of": today, "total": total, "advance": up,
                "decline": rt.get("down", 0), "limit_up": limit_up,
                "limit_down": rt.get("limit_down", 0),
                "strength": round(up / total * 100) if total else 0,
                "source": "realtime", "data_ts": rt.get("ts"),
                "data_stale": bool(rt.get("stale"))}
    # ② 回退: 日线宽度(历史/非交易时段/快照未就绪)。读失败就抛(由 collect_block 标降级)
    from app.services.market_breadth import market_breadth
    series = market_breadth(request.app.state.repo, days=1)
    if not series:
        return {}
    d = series[-1]
    total = d.get("total", 0) or 0
    up = d.get("up", 0) or 0
    return {"as_of": d.get("date", ""), "total": total, "advance": up,
            "decline": d.get("down", 0), "limit_up": d.get("limit_up", 0),
            "limit_down": d.get("limit_down", 0),
            "strength": round(up / total * 100) if total else 0,
            "source": "daily"}


def _scheduler_payload(request: Request) -> dict:
    'jobs.scheduler 契约(用户端"交易时段/下次新闻"): 之前快照缺此字段, 前端读 undefined'
    from app.services.trade_calendar import is_trading_time
    # 交易时段判定失败就抛(由 collect_block 标降级): 以前按"休市"兜底, 盘中会显示"非交易时段"
    payload = {"enabled": True, "status": "运行中", "next_news_fetch_at": "",
               "market_open": bool(is_trading_time(data_dir=_data_dir(request)))}
    sched = getattr(request.app.state, "scheduler", None)
    if sched is None:
        payload.update({"enabled": False, "status": "未启动"})
        return payload
    try:
        job = sched.get_job("qt_news_sync")
        nrt = getattr(job, "next_run_time", None)
        if nrt is not None:
            payload["next_news_fetch_at"] = nrt.isoformat(timespec="seconds")
    except Exception as e:
        logger.debug("next_news_fetch_at 读取失败: %s", e)
    return payload


def _logs_payload(limit: int = 30) -> dict:
    """logs 契约(用户端"运行日志"): 把 log_buffer 环形日志映射成旧前端 {ts,job,stage,message}。"""
    from app.services import log_buffer
    raw = log_buffer.read(limit=200).get("items", [])   # 读失败就抛(由 collect_block 标降级)
    items: list[dict] = []
    for r in raw:
        job = _LOG_JOB_BY_CATEGORY.get(str(r.get("category", "")))
        if not job:
            continue
        msg = str(r.get("msg", ""))
        lv = str(r.get("level_raw", ""))
        if lv in ("ERROR", "CRITICAL", "WARNING"):
            stage = "error"
        elif any(k in msg for k in ("完成", "成功", "已同步", "已抓取", "已运行", "已执行")):
            stage = "finish"
        else:
            stage = ""
        items.append({"ts": r.get("ts", ""), "job": job, "stage": stage, "message": msg[:200]})
        if len(items) >= limit:
            break
    return {"items": items}


def _followed_model_payload(request: Request) -> dict:
    """当前跟随的模型(移动端 followed_model): 用于置顶/显示名。"""
    from app.services.model_runner import user_follow
    from app.services.quant_models import ModelStore
    username = getattr(request.state, "frontend_username", "")
    if not username:
        return {}
    info = user_follow(_data_dir(request), username)
    if not info:
        return {}
    m = ModelStore(_data_dir(request)).get(info.get("model_id", ""))
    return _model_to_front(m, _data_dir(request), request) if m else {}


def _snapshot_payload(request: Request, as_of: str = "") -> dict:
    glob = _snapshot_global(request, as_of)
    # 取数失败的块: 全局部分(随 SWR 缓存存下的)+ 下面每请求算的用户态部分, 汇成顶层
    # degraded_blocks。复制一份再追加, 不改缓存里的原列表。
    degraded: list[dict] = list(glob.get("_degraded") or [])
    # 用户态字段(每请求, 轻): 之前缺失导致移动端跟随状态/资金/情绪全空 —— 补齐契约。
    profile = collect_block(degraded, "frontend_profile", "用户设置读取失败",
                            front_profile, request) or {}
    subs = (collect_block(degraded, "subscriptions", "订阅读取失败",
                          front_subscriptions, request) or {}).get("items", [])
    _hist = is_history_view(as_of)
    _acct = _account_payload(request)
    _jobs = {"scheduler": collect_block(degraded, "jobs", "交易时段判定失败",
                                        _scheduler_payload, request)}
    _logs = collect_block(degraded, "logs", "运行日志读取失败", _logs_payload)
    _readiness = collect_block(degraded, "model_readiness", "交易准备状态读取失败",
                               _model_readiness_payload, request)
    return {
        # ⚠️ 账户/调度/日志都**没有**按历史日回放的实现(账户要 lot 级重放才做得到) ——
        # 选了历史日期时如实标成 current, 不冒充那天的账户(见 _mark_current 的说明)。
        "trading_account": _mark_current(_acct) if _hist else _acct,
        "frontend_profile": profile,
        "followed_model": _followed_model_payload(request),
        "subscriptions": subs,
        # 调度/日志契约(交易时段·下次新闻·运行日志): 之前缺失 → 恒"休市/-/暂无日志"
        "jobs": _mark_current(_jobs) if _hist else _jobs,
        "logs": _mark_current(_logs) if _hist else _logs,
        # 顶层汇总: 前端据此显示一条横幅, 说明这一页里哪些块不是那天的口径。
        # 不给前端"自己去逐块看 data_scope"的活 —— 那种活迟早有人漏掉一块。
        "history_notice": ({
            "as_of": as_of,
            "message": "已切到历史日期: 新闻与推荐信号按该日呈现; 账户、市场情绪、"
                       "大盘宽度、策略模型指标、调度与日志暂不支持回放, 显示的是当前值。",
            "current_scope_blocks": ["trading_account", "market_sentiment",
                                     "market_breadth", "strategy_models", "jobs", "logs"],
        } if _hist else {}),
        "news": glob["news"],
        "recommendations": glob["recommendations"],
        # daily_plan 与 recommendations 同物, 不再重复序列化(体积翻倍, 梳理P1#3);
        # 前端 this.plan 已 fallback 到 recommendations。
        "strategy_models": glob["strategy_models"],
        "market_sentiment": glob["market_sentiment"],
        "market_breadth": glob["market_breadth"],
        "as_of": as_of or date.today().isoformat(),

        "app_version": _app_version(),
        # 契约补齐(梳理P1#2: 前端在读但后端一直不发, "数据日期/新闻数/就绪卡"恒空)
        "status_payload": {
            "frontend_version": _app_version(),
            "data_date": (glob["news"] or {}).get("data_date", ""),
            "news_count": (glob["news"] or {}).get("count", 0),
        },
        "model_readiness": _readiness,
        # 取数失败的块 [{block, reason}]: 这些块的值是 None, 前端显示"取数失败"而不是"没有"。
        # 与 history_notice 同一思路: 顶层汇总, 不让前端逐块去猜。
        "degraded_blocks": degraded,
    }


def _model_readiness_payload(request: Request) -> dict:
    '跟随模型的"交易准备"卡(梳理P1#2): 从跟随关系+模型状态推导, 不再恒空'
    from app.services.model_runner import user_follow
    from app.services.quant_models import ModelStore
    username = getattr(request.state, "frontend_username", "")
    if not username:
        return {}
    # 以下读失败就抛(由 collect_block 标降级): 以前回 {}, 桌面版把它显示成"未跟随"
    info = user_follow(_data_dir(request), username)
    if not info:
        return {"status": "", "can_trade": False,
                "next_actions": ["前往「策略」选择一个已上架模型跟随"]}
    m = ModelStore(_data_dir(request)).get(str(info.get("model_id") or ""))
    if not m:
        return {"status": "blocked", "can_trade": False,
                "next_actions": ["所跟模型已不存在, 请重新选择模型"]}
    front = _model_to_front(m, _data_dir(request), request)
    # has_track_record 由 _model_to_front 写在 quality.has_track_record 下(见上方
    # 该函数的 "quality" 字段), 这里之前误读 front.get("meta")(front 根本没有 meta
    # 这个键) —— 恒空字典, 导致有真实交割记录的模型永远判不出 verified。
    quality = front.get("quality", {}) if isinstance(front, dict) else {}
    if not m.listed:
        return {"status": "blocked", "can_trade": False,
                "next_actions": ["所跟模型已下架, 请重新选择上架模型"]}
    status = "verified" if quality.get("has_track_record") else (
        "ready" if m.status == "active" else "needs_data")
    return {"status": status, "can_trade": True, "next_actions": []}


@router.get("/api/front/snapshot")
def front_snapshot(request: Request, as_of: str = Query(default="")):
    return _snapshot_payload(request, as_of)


def _public_projection(request: Request, as_of: str) -> dict:
    '匿名公开快照: **按字段白名单从公共数据正向组装**'
    glob = _snapshot_global(request, as_of)     # 纯公共 + 走 SWR 缓存, 无用户态、无写
    news = glob.get("news") or {}
    # 只带公共块的降级记录(recommendations 在匿名路径下本就不给, 不报它的失败)
    degraded = [d for d in (glob.get("_degraded") or [])
                if d.get("block") in ("market_sentiment", "market_breadth")]
    sched = collect_block(degraded, "jobs", "交易时段判定失败", _scheduler_payload, request)
    _hist = is_history_view(as_of)


    history_notice = ({
        "as_of": as_of,
        "message": "已切到历史日期: 新闻按该日呈现; 市场情绪与大盘宽度暂不支持回放, "
                   "显示的是当前值。",
        "current_scope_blocks": ["market_sentiment", "market_breadth"],
    } if _hist else {})
    return {
        # —— 公共可见 ——
        "news": news,
        # 取数失败时是 None(见 degraded_blocks), 不再 `or {}` 把失败抹成"空"
        "market_sentiment": glob.get("market_sentiment"),
        "market_breadth": glob.get("market_breadth"),
        "jobs": {"scheduler": sched},   # 交易时段/下次新闻, 非用户态
        "history_notice": history_notice,
        "degraded_blocks": degraded,
        "as_of": as_of or date.today().isoformat(),
        "app_version": _app_version(),
        "status_payload": {
            "frontend_version": _app_version(),
            "data_date": news.get("data_date", ""),
            "news_count": news.get("count", 0),
        },
        # —— 需登录才给, 这里显式给空并**说明原因**(前端契约要求键存在) ——
        # 不是"忘了填", 所以带 requires_login 标记, 免得以后有人当成数据缺失去"修"。
        "recommendations": {"items": [], "requires_login": True},
        "strategy_models": {"items": [], "requires_login": True},
        "trading_account": {"total_asset": 0, "cash": 0, "market_value": 0,
                            "total_pnl": 0, "return_pct": 0, "positions": [], "deals": [],
                            "requires_login": True},
        "logs": {"items": []},
        "frontend_profile": {},
        "subscriptions": [],
        "followed_model": {},
        "model_readiness": {},
    }


@router.get("/api/front/public_snapshot")
def front_public_snapshot(request: Request, as_of: str = Query(default="")):
    return _public_projection(request, as_of)


@router.get("/api/front/daily_review")
def front_daily_review(request: Request, as_of: str = Query(default="")):
    news = _news_payload(request, as_of)
    return {
        "news": news.get("items", [])[:20],
        "events": news.get("events", []),
        "as_of": as_of or date.today().isoformat(),
        "summary": "",
    }
