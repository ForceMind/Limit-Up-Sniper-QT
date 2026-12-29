'compat 公共件: 数据目录/账户载荷/新闻载荷/推荐载荷等被多个域共用的 helper'
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

logger = logging.getLogger(__name__)
# 路由器由 common 持有, 各域模块 import 它注册端点 —— 单一 router 实例,
# 保证路由清单与拆分前逐条一致(tests/snapshots/routes.json 棘轮盯着)。
router = APIRouter(tags=["compat"])


def unavailable(reason: str) -> HTTPException:
    '用户端取数失败的唯一出口: 记 warning(带当前异常堆栈) + 返回 503 中文原因'
    logger.warning("用户端取数失败: %s", reason, exc_info=True)
    return HTTPException(status_code=503, detail=reason)


def collect_block(degraded: list, block: str, reason: str, fn, *args, default=None):

    try:
        return fn(*args)
    except Exception:
        logger.warning("快照块降级 %s: %s", block, reason, exc_info=True)
        degraded.append({"block": block, "reason": reason})
        return default


_SOURCE_CN = {
    "cls": "财联社", "eastmoney": "东方财富", "sina": "新浪财经", "ths": "同花顺",
    "yicai": "第一财经", "cctv": "新闻联播", "jrj": "金融界", "cnstock": "中国证券网",
    "wallstreetcn": "华尔街见闻", "stcn": "证券时报", "21jingji": "21财经",
    "caixin": "财新", "nbd": "每日经济新闻", "legacy": "历史归档",
}


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.repo.store.data_dir)


def _paper(request: Request):
    from app.services.paper_account import PaperAccount
    return PaperAccount(request.app.state.repo.store.data_dir)


def _last_prices(request: Request, codes: list[str]) -> dict[str, float]:

    from app.services.price_lookup import last_close_prices
    return last_close_prices(request.app.state.repo, codes)


def _instrument_names(request: Request, codes: list[str]) -> dict[str, str]:
    """代码→股票名: 走 services/stock_names 单一真源(带 TTL 缓存+维表自愈),
    梳理P2: 不再在此另读一遍 instruments.parquet(旧版每次读盘无缓存)。"""
    if not codes:
        return {}
    try:
        from app.services.stock_names import resolve_stock_names
        return resolve_stock_names(request.app.state.repo, codes)
    except Exception:
        return {}


def _source_cn(src: str) -> str:
    key = (src or "").strip().lower()
    for k, v in _SOURCE_CN.items():
        if k in key:
            return v
    return src or "快讯"


def _account_payload(request: Request) -> dict:
    """用户交易账户: 已跟踪模型 → 该用户的跟踪账户(从模型初始资金起步);
    未跟踪 → 默认手动模拟盘账户。"""
    from app.services.model_runner import user_follow
    from app.services.paper_account import PaperAccount

    data_dir = _data_dir(request)
    username = getattr(request.state, "frontend_username", "")
    acc = None
    _model_id = ""   # 跟随的模型id(若有), 供下面 join 决策依据(reason)用
    if username:
        info = user_follow(data_dir, username)
        if info:
            _model_id = str(info.get("model_id") or "")

            from app.services.quant_models import ModelStore
            _m = ModelStore(data_dir).get(_model_id)
            _cash = _m.initial_capital if _m else 1_000_000.0
            acc = PaperAccount(data_dir, initial_cash=_cash,
                               account_id=info.get("account_id", ""))
    if acc is None:
        acc = _paper(request)
    acc.settle_t1()
    codes = list(acc.state["positions"].keys())
    _lp = _last_prices(request, codes)
    snap = acc.snapshot(_lp)
    # 展示层自愈: 历史污染的假股票名(新闻标题)强制用维表真名覆盖
    from app.services.stock_names import heal_names
    heal_names(request.app.state.repo, snap.get("positions", []))


    from app.services.control_store import account_trades


    _all_trades = account_trades(_data_dir(request), acc)
    raw_trades = _all_trades[-400:]
    _trades_truncated = len(_all_trades) > len(raw_trades)
    # 停牌误卖冲正配对(单一真源: trade_reversal.py) —— 提前到这里算好, 下面①逐笔
    # 打标供前端聚合(如「累计已实现盈亏曲线」)跳过用, ②_realized_total 汇总用,
    # ③_build_plan_history 用同一份判据过滤。三处共享同一次计算结果, 不重复扫描。
    from app.services.trade_reversal import excluded_trade_ids
    _excluded_ids = excluded_trade_ids(_all_trades)


    _reason_by_action: dict[str, str] = {}
    if _model_id:
        from app.services.model_runner import recent_actions
        for _a in recent_actions(data_dir, _model_id, limit=5000):
            _aid = str(_a.get("action_id") or "")
            if _aid:
                _reason_by_action[_aid] = str(_a.get("reason", "") or "")
    def _enrich_trade(t: dict, i: int) -> dict:
        '单笔成交富化: 补齐前端展示字段(费用拆分/同步持仓识别/方向/原因等)'
        fee = float(t.get("fee", 0) or 0)
        amount = float(t.get("amount", 0) or 0)
        is_sell = str(t.get("side", "")).upper() == "SELL"


        fd = t.get("fee_detail") or {}
        _aid = str(t.get("source_action_id") or "")


        _is_seed = (not is_sell) and bool(_model_id) and (
            bool(t.get("seed_sync")) or not _aid)
        return {
            **t,
            "seed_sync": _is_seed,
            "deal_id": _aid or f"{t.get('date','')}-{t.get('code','')}-{t.get('side','')}-{i}",
            "total_fee": fee,
            "commission": float(fd.get("commission", fee) or 0),
            "stamp_duty": float(fd.get("stamp", 0) or 0),
            "transfer_fee": float(fd.get("transfer", 0) or 0),
            "impact_cost": float(fd.get("impact", 0) or 0),   # 预估冲击成本(估算, 非实扣)
            "realized_pnl": float(t.get("realized_pnl", 0) or 0),


            "excluded_from_stats": _aid in _excluded_ids,
            "net_amount": round(amount - fee, 2) if is_sell else round(-(amount + fee), 2),
            # 前端交割单/成交列表读 direction 显示"买/卖"; 账本里只有 side。
            # 缺它时交割单那一列**整列空白**(该处没写 || side 兜底)。
            "direction": ("同步持仓" if _is_seed else "买入") if not is_sell else "卖出",
            # 优先 outbox join(模型动作的决策依据); 账本自带 reason 兜底 ——
            # 跟随建仓回放不走 outbox(无 action_id), 它的说明直接落在成交记录里。
            "reason": _reason_by_action.get(_aid, "") or str(t.get("reason") or ""),
        }

    trades = [_enrich_trade(t, i) for i, t in enumerate(raw_trades)]
    trades.reverse()   # 最新在前
    heal_names(request.app.state.repo, trades)


    trades = [t for t in trades if not t.get("excluded_from_stats")]


    _closed_positions_input = [_enrich_trade(t, i) for i, t in enumerate(_all_trades)]
    heal_names(request.app.state.repo, _closed_positions_input)
    from app.services.position_lifecycle import build_closed_positions
    closed_positions = build_closed_positions(_closed_positions_input, data_dir)
    today_str = date.today().isoformat()
    today_deals = [t for t in trades if str(t.get("date", "")) == today_str]
    history_deals = [t for t in trades if str(t.get("date", "")) != today_str]


    _positions = snap.get("positions", [])
    for _p in _positions:
        _p.setdefault("pnl_amount", _p.get("pnl", 0.0))
        _qty, _avail = int(_p.get("qty", 0) or 0), int(_p.get("available_qty", 0) or 0)
        _p.setdefault("frozen_qty", max(0, _qty - _avail))
    _entry_dates = {c: p.get("entry_date", "")
                    for c, p in acc.state.get("positions", {}).items()}


    _pending_dates = {c: sorted({lot.get("entry_date", "") for lot in (p.get("unsettled_lots") or [])
                                 if lot.get("entry_date")})
                     for c, p in acc.state.get("positions", {}).items()}
    for _p in _positions:
        _p.setdefault("entry_date", _entry_dates.get(_p.get("code", ""), ""))
        _p.setdefault("pending_entry_dates", _pending_dates.get(_p.get("code", ""), []))


    _unrealized_total = round(sum(float(p.get("pnl") or 0) for p in _positions), 2)


    _realized_total = round(sum(float(t.get("realized_pnl") or 0) for t in _all_trades
                                if str(t.get("source_action_id") or "") not in _excluded_ids), 2)

    # 账户内取数失败的子块(目前只有风控拒单): 对应值为 None, 不再截断成部分列表冒充全部
    _acct_degraded: list[dict] = []
    # 字段名对齐原前端契约
    return {
        "total_asset": snap.get("total_asset", 0.0),
        "initial_cash": float(acc.state.get("initial_cash", 0) or 0),  # 资金规模(跟随模型的初始资金)
        "cash": snap.get("cash", 0.0),
        "available_cash": snap.get("cash", 0.0),          # 别名: 手机首屏「可用资金」
        "market_value": snap.get("market_value", 0.0),
        "total_pnl": snap.get("total_pnl", 0.0),
        "unrealized_pnl": _unrealized_total,               # 当前持仓浮动盈亏(不含已实现)
        "realized_pnl": _realized_total,                  # 账本已实现盈亏合计
        "return_pct": snap.get("total_pnl_pct", 0.0),
        "positions": _positions,
        "holdings": _positions,
        "deals": trades,
        "trades": trades,
        "today_deals": today_deals,
        "history_deals": history_deals,
        "closed_positions": closed_positions,
        "orders": [],            # 即时成交模型无挂单
        # 风控拒单流水(评审: 之前恒空): 跟随者读所跟模型的拒单(model_<id>), 未跟随无拒单
        "risk_rejections": collect_block(_acct_degraded, "risk_rejections", "风控拒单读取失败",
                                         _risk_rejections_for, request, data_dir, username),
        "delivery_records": trades,   # A股交割单含买卖两向, 全量成交即交割记录
        # 是否被 400 上限截断 —— 前端据此提示, 别让用户以为"一个月只有这些"
        "trades_truncated": _trades_truncated,
        "trades_cap": 400,
        # 每日成交复盘(评审: 历史"计划"未持久化无法回填, 改从真实成交按日聚合)
        "plan_history": _build_plan_history(raw_trades, _lp),
        # 取数失败的子块 [{block, reason}](统一出口 collect_block)。放在最后: 上面各项求值时
        # 才会往里追加, dict 字面量按书写顺序求值, 到这里列表已完整
        "degraded_blocks": _acct_degraded,
    }


def _risk_rejections_for(request: Request, data_dir, username: str) -> list:
    """读风控拒单流水; 跟随用户只看所跟模型(model_<id>)的拒单。"""
    from app.services.model_runner import user_follow
    from app.services.risk_gateway import read_rejections
    from app.services.stock_names import heal_names
    want = ""
    if username:
        info = user_follow(data_dir, username)
        mid = str((info or {}).get("model_id") or "")
        if mid:
            want = f"model_{mid}"
    # 读失败就抛(由 _account_payload 的 collect_block 标降级): 以前 debug 一行后返回已读到的
    # 部分列表, 用户看到的拒单比实际少却无从知道
    out = []
    for i, r in enumerate(read_rejections(data_dir, limit=200).get("items", [])):
        if want and str(r.get("account", "")) != want:
            continue
        ts = str(r.get("ts", ""))
        reasons = r.get("reasons", []) or []
        out.append({
            "id": f"{ts}-{r.get('code', '')}-{i}",
            "code": r.get("code", ""), "name": "", "side": r.get("side", ""),
            "qty": r.get("qty"), "price": r.get("price"),
            "date": ts[:10], "reasons": reasons,
            "reason": "; ".join(str(x) for x in reasons) if reasons else "",
        })
        if len(out) >= 50:
            break
    heal_names(request.app.state.repo, out)
    return out


def _build_plan_history(trades: list, last_prices: dict) -> list:
    '每日成交复盘: 账户成交按日聚合, FIFO 匹配买→卖算每单收益'
    from collections import defaultdict, deque

    from app.services.trade_reversal import exclude_reversed

    trades = exclude_reversed(trades)
    signals_by_date: dict = defaultdict(list)
    open_buys: dict = defaultdict(deque)   # code -> 未匹配卖出的买单信号
    for t in trades:
        side = str(t.get("side", "")).upper()
        code = str(t.get("code", ""))
        d = str(t.get("date", ""))
        if side == "BUY":
            tm = str(t.get("time", ""))[:5]
            sig = {"code": code, "name": t.get("name", ""), "buy_score": t.get("buy_score"),
                   "execute_on": (d + (" " + tm if tm else "")),
                   "reason": t.get("reason", ""),
                   "outcome": {"buy_date": d, "buy_price": t.get("price"),
                               "qty": int(t.get("qty", 0) or 0),
                               "status": "持有中", "pnl_pct": None, "pnl": None}}
            signals_by_date[d].append(sig)
            open_buys[code].append(sig)
        elif side == "SELL" and open_buys[code]:
            sig = open_buys[code].popleft()   # FIFO: 最早的未平买单
            oc = sig["outcome"]
            oc["sell_date"] = d
            oc["sell_price"] = t.get("price")
            oc["sell_reason"] = t.get("reason", "")
            oc["status"] = "已卖出"
            bp = float(oc.get("buy_price") or 0)
            sp = float(t.get("price") or 0)
            oc["pnl_pct"] = round((sp - bp) / bp * 100, 2) if bp > 0 else None
            # ¥ 已实现盈亏: 优先用卖单账本记的 realized_pnl(含费用), 无则按价差×股数估
            rp = t.get("realized_pnl")
            oc["pnl"] = round(float(rp), 2) if rp is not None else round((sp - bp) * oc["qty"], 2)
    # 未平仓的用现价算浮动收益(¥ 与 %)
    for code, q in open_buys.items():
        lp = float(last_prices.get(code) or 0)
        for sig in q:
            oc = sig["outcome"]
            oc["last_price"] = lp or None
            bp = float(oc.get("buy_price") or 0)
            if lp > 0 and bp > 0:
                oc["pnl_pct"] = round((lp - bp) / bp * 100, 2)
                oc["pnl"] = round((lp - bp) * oc["qty"], 2)
    days = []
    for d in sorted(signals_by_date.keys(), reverse=True):
        sigs = signals_by_date[d]
        sold = [s for s in sigs if s["outcome"]["status"] == "已卖出"]
        holding = [s for s in sigs if s["outcome"]["status"] != "已卖出"]
        avg = round(sum(float(s["outcome"].get("pnl_pct") or 0) for s in sold) / len(sold), 2) if sold else 0
        realized = round(sum(float(s["outcome"].get("pnl") or 0) for s in sold), 2)
        floating = round(sum(float(s["outcome"].get("pnl") or 0) for s in holding), 2)
        days.append({"date": d, "signal_count": len(sigs), "sold_count": len(sold),
                     "holding_count": len(holding), "avg_sold_pnl_pct": avg,
                     "realized_pnl": realized, "float_pnl": floating,
                     "total_pnl": round(realized + floating, 2), "signals": sigs})
    return days


def _news_payload(request: Request, as_of: str = "", limit: int = 200) -> dict:
    from app.services.news_sync import load_news
    df = load_news(_data_dir(request))   # archive+delta 合并(梳理P2 增量存储)
    from app.services.news_ai import load_analysis
    ai = load_analysis(_data_dir(request))   # 唯一读出口(archive+delta)
    if df.is_empty():
        return {"items": [], "events": [], "count": 0,
                "requested_date": as_of, "data_date": "", "has_requested_date_data": False}
    if "time" in df.columns:
        df = df.sort("time", descending=True)
    rows = df.to_dicts()


    has_date_data = True
    if as_of:
        has_date_data = any(str(r.get("time", ""))[:10] == as_of for r in rows)
        rows = [r for r in rows if str(r.get("time", ""))[:10] <= as_of]
    lim = max(1, min(int(limit or 200), 500))
    # 多源合并(news_dedup): sources 在本接口与 source 口径一致 —— 一律映射中文名。
    from app.services.news_dedup import split_sources
    items = [{"id": r.get("id", ""), "time": r.get("time", ""),
              "source": _source_cn(r.get("source", "")),
              "sources": [_source_cn(s) for s in
                          split_sources(r.get("sources"), str(r.get("source") or ""))],
              "source_count": int(r.get("source_count") or 1),
              "title": r.get("title", ""), "text": r.get("title", ""),
              "content": r.get("content", "")} for r in rows[:lim]]
    # 结构化事件: AI 分析 join 原新闻(取时间/来源), 字段对齐旧 Vue 契约 ——
    # sentiment 需**数值**(>=0利好/<0利空), impact_score>=70 算高影响,
    # code/name 用于"已关联"筛选。曾给文本情绪+缺字段 → 移动端筛选全失效。
    events = []
    if not ai.is_empty():
        meta = {r.get("id"): r for r in rows[:2000]}
        ai_rows = ai.to_dicts()
        for r in ai_rows:
            src = meta.get(r.get("news_id")) or {}
            codes = [c for c in str(r.get("codes", "")).split(",") if c.strip()]
            names = [n for n in str(r.get("names", "")).split(",") if n.strip()]
            senti_txt = str(r.get("sentiment", ""))
            senti = 1.0 if senti_txt == "利好" else (-1.0 if senti_txt == "利空" else 0.0)
            events.append({
                "event_id": r.get("news_id", ""),
                "time": src.get("time", ""),
                "date": str(src.get("time", ""))[:10],
                "source": _source_cn(src.get("source", "")),
                "title": r.get("title", ""),
                "text": r.get("title", ""),
                "reason": r.get("reason", ""),
                "code": codes[0] if codes else "",
                "name": names[0] if names else "",
                "codes": codes,
                "names": names,
                "sentiment": senti,
                # 高影响=关联到个股的明确情绪事件(阈值70, 与前端筛选一致)
                "impact_score": 80 if (codes and senti != 0) else 55,
                "ai_score": 80 if senti != 0 else 55,
                "event_type": r.get("category", ""),
                "industry": r.get("category", ""),
            })
        # 事件同样受 as_of 过滤(截止该日), 与 items 口径一致
        if as_of:
            events = [e for e in events if str(e.get("time", ""))[:10] <= as_of]
        # 有时间的排前面, 按时间倒序
        events.sort(key=lambda e: e.get("time") or "", reverse=True)
        events = events[:100]
    data_date = items[0]["time"][:10] if items else ""
    # count = 请求日(或最新日)新闻数, 供前端"最新新闻"显示
    target_date = as_of or data_date
    today_count = sum(1 for r in rows if str(r.get("time", ""))[:10] == target_date) if target_date else len(rows)
    return {
        "items": items, "events": events,
        "count": today_count,
        "total_count": len(rows),
        "requested_date": as_of or data_date, "data_date": data_date,
        "has_requested_date_data": has_date_data,
    }


def _recommendations_payload(request: Request, as_of: str = "") -> dict:


    today = date.today()
    target = today
    is_historical = False
    if as_of:
        try:
            target = date.fromisoformat(as_of)
            is_historical = target != today
        except ValueError:
            target = today   # 格式不合法: 沿用原有兜底(当"今天"处理), 不算历史请求

    if not is_historical:
        # 盘中实时信号优先(今日): 让"买入"推荐池在交易时段活起来。
        # 同股多条信号聚合成一张卡, 补齐 Vue 买入卡契约(name/buy_score/components/
        # industry/event_count) —— 曾只给 code, 前端全显示 0/空名。
        try:
            from app.services.intraday_signal import read_signals
            sigs = read_signals(request.app.state.repo.store.data_dir, limit=30)
            if sigs:
                names = _instrument_names(request, [s["code"] for s in sigs])
                grouped: dict[str, list[dict]] = {}
                for s in sigs:
                    grouped.setdefault(s["code"], []).append(s)
                items = []
                for code, group in grouped.items():
                    n = len(group)
                    latest = group[0]
                    items.append({
                        "code": code,
                        "name": names.get(code, ""),
                        "action": "盘中信号",
                        "buy_score": latest.get("buy_score", latest.get("score")),
                        "sell_score": latest.get("sell_score"),
                        "score": latest.get("score"),


                        "industry": "",
                        "event_type": latest.get("category", "盘中信号"),
                        "event_count": n,
                        "strength": latest.get("strength", ""),
                        "sentiment_label": latest.get("sentiment_label", ""),
                        "reason": latest.get("reason", "") or latest.get("title", ""),
                        "model": "盘中新闻驱动",
                        "components": latest.get("components", {}),
                        "events": [{"title": s.get("title", ""), "reason": s.get("reason", "")}
                                   for s in group],
                    })
                items.sort(key=lambda x: -(x.get("buy_score") or 0))
                return {"items": items, "buy_list": items, "strategy_params": {},
                        "requested_date": as_of or today.isoformat(), "data_date": today.isoformat(),
                        "has_requested_date_data": True}
        except Exception:
            # 读盘中信号失败就抛: 以前 debug 一行后落到下面的日线分支(当前恒空), 页面显示
            # "今日暂无达标信号"。快照经 collect_block 标降级, 单独接口经 unavailable 回 503。
            logger.warning("盘中信号读取失败", exc_info=True)
            raise

    from app.services.quant_models import ModelStore, runs_daily_strategy
    store = ModelStore(request.app.state.repo.store.data_dir)
    strategy_engine = request.app.state.strategy_engine
    all_models = store.list()


    all_models = [m for m in all_models if runs_daily_strategy(m)]
    # 只用正式上架的模型(移除"无上架则回退active/bound"兜底): 旧回退导致后台下架后
    # 用户端仍显示旧模型信号(两步上架制修复)。无上架日线模型时该区块为空是正确状态。
    models = [m for m in all_models if m.listed]

    items: list[dict] = []
    seen: set[str] = set()
    for m in models[:5]:
        try:
            res = strategy_engine.run(m.genome.strategy_id, target, params=m.genome.params or {})
        except Exception as e:
            logger.info("推荐信号跑策略失败 %s: %s", m.genome.strategy_id, e)
            continue
        for row in (res.rows or [])[:20]:
            code = str(row.get("symbol") or row.get("code") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            items.append({
                "code": code,
                "name": row.get("name", ""),
                "action": "买入候选",
                "score": row.get("score", res.scores.get(code) if hasattr(res, "scores") else None),
                "model": m.name,
                "events": [],
            })
    result = {
        "items": items,
        "buy_list": items,
        "strategy_params": {},
        "requested_date": as_of or target.isoformat(),
        "data_date": target.isoformat(),
        "has_requested_date_data": bool(items),
    }
    if is_historical:


        result["data_scope"] = "as_of"
    return result


def _username(request: Request) -> str:
    return getattr(request.state, "frontend_username", "") or "user"


# 这两个既是 /api/front 路由、又被 snapshot 域当 helper 复用 —— 按本包的规则
# (跨域使用即进 common)放在这里, 避免 snapshot→account 的域间依赖。

@router.get("/api/front/profile")
def front_profile(request: Request):
    from app.services import frontend_users
    return frontend_users.get_profile(str(_data_dir(request)), _username(request))

@router.get("/api/front/subscriptions")
def front_subscriptions(request: Request):
    """用户的跟踪订阅(当前跟踪的上架模型)。"""
    from app.services.model_runner import user_follow
    from app.services.quant_models import ModelStore

    username = _username(request)
    info = user_follow(_data_dir(request), username)
    subs = []
    if info:
        store = ModelStore(_data_dir(request))
        m = store.get(info.get("model_id", ""))
        if m:
            subs.append({
                "model_id": m.id, "name": m.name, "status": "active",
                "strategy_id": m.genome.strategy_id,
                "followed_at": info.get("followed_at", ""),
                "initial_capital": m.initial_capital,
            })
    return {"items": subs, "subscriptions": subs}
