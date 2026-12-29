'账户与会话域: 交易账户、登录态、订阅、模型动作、跟随账户绑定与运行'
from __future__ import annotations

import logging

import polars as pl
from fastapi import Body, Query, Request

logger = logging.getLogger(__name__)
from app.api.user_bff.common import (
    _account_payload,
    _data_dir,
    _last_prices,
    _username,
    collect_block,
    router,
)


@router.get("/api/quant/trading_account")
def trading_account(request: Request):
    return _account_payload(request)


@router.get("/api/front/session")
def front_session(request: Request) -> dict:
    '当前请求被**服务端**认定为哪个前端用户'
    uname = getattr(request.state, "frontend_username", "") or ""
    return {"username": uname, "authenticated": bool(uname)}


@router.post("/api/front/profile")
def front_update_profile(request: Request, payload: dict = Body(default_factory=dict)):
    from app.services import frontend_users
    return frontend_users.update_profile(str(_data_dir(request)), _username(request), payload)


@router.post("/api/front/subscriptions")
def front_add_subscription(request: Request, payload: dict = Body(default_factory=dict)):
    """跟踪上架模型(首次/切换 = 按模型初始资金从零开始, 原产品资金重置设计)。"""
    from app.services.model_runner import follow_model
    from app.services.quant_models import ModelStore

    store = ModelStore(_data_dir(request))
    mid = str(payload.get("model_id") or "")
    m = store.get(mid)
    if not m:
        return {"status": "error", "reason": "模型不存在"}
    # 跟随即接管组合: 现价优先**实时行情**(盘中真实价), 回退日K收盘, 再回退模型成本;
    # 响应带 price_source 让前端明确降级情况(评审P2-1)。
    from app.services.paper_account import PaperAccount
    macc = PaperAccount(_data_dir(request), initial_cash=m.initial_capital,
                        account_id=f"model_{m.id}")
    codes = list(macc.state.get("positions", {}).keys())
    rt = _realtime_prices(request, codes)
    daily = _last_prices(request, [c for c in codes if c not in rt]) if codes else {}
    prices = {**daily, **rt}
    if not codes:
        source = "none"
    elif len(rt) == len(codes):
        source = "realtime"
    elif rt:
        source = "mixed"
    elif daily:
        source = "daily_close"
    else:
        source = "model_cost"
    res = follow_model(str(_data_dir(request)), _username(request), m, last_prices=prices)
    if isinstance(res, dict):
        res["price_source"] = source
    return res


def _realtime_prices(request: Request, codes: list[str]) -> dict[str, float]:
    """实时最新价(quote_service 盘中快照); 不可用/缺失返回空由调用方回退。"""
    qs = getattr(request.app.state, "quote_service", None)
    if qs is None or not codes:
        return {}
    try:
        df = qs.get_quotes_compat()
        if df.is_empty() or "last_price" not in df.columns:
            return {}
        sub = df.filter(pl.col("symbol").is_in(codes)).select(["symbol", "last_price"])
        return {r["symbol"]: float(r["last_price"])
                for r in sub.to_dicts() if r.get("last_price")}
    except Exception as e:
        logger.debug("实时价获取失败(回退日K): %s", e)
        return {}


@router.get("/api/front/model_actions")
def front_model_actions(request: Request, model_id: str = Query(default=""),
                        limit: int = Query(default=30, ge=1, le=100)):
    """跟随模型的操作记录+原因(用户端"模型为什么这么操作")。默认取当前跟随的模型;
    可传 model_id 看任一**上架**模型(未上架不对用户暴露)。"""
    from app.services.model_runner import recent_actions, user_follow
    from app.services.quant_models import ModelStore
    from app.services.stock_names import heal_names
    data_dir = _data_dir(request)
    mid = model_id.strip()
    if not mid:
        info = user_follow(data_dir, _username(request)) or {}
        mid = str(info.get("model_id") or "")
    m = ModelStore(data_dir).get(mid) if mid else None
    if not m or not m.listed:
        return {"model_id": "", "model_name": "", "items": []}
    items = recent_actions(data_dir, m.id, limit)


    degraded: list[dict] = []
    items = collect_block(degraded, "reversal_filter", "冲正配对排除失败, 列表可能含已冲正的误卖记录",
                          _drop_reversed_actions, data_dir, m, items, default=items)
    heal_names(request.app.state.repo, items)
    return {"model_id": m.id, "model_name": m.name, "items": items, "degraded_blocks": degraded}


def _drop_reversed_actions(data_dir, m, items: list[dict]) -> list[dict]:
    """去掉停牌误卖冲正配对的那两条操作(判据单一真源 trade_reversal.excluded_trade_ids)。"""
    from app.services.paper_account import PaperAccount
    from app.services.trade_reversal import excluded_trade_ids
    acc = PaperAccount(data_dir, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    excluded = excluded_trade_ids(acc.state.get("trades", []) or [])
    if not excluded:
        return items
    return [a for a in items if str(a.get("action_id") or "") not in excluded]


@router.get("/api/front/subscriptions/plan")
def front_subscription_plan(request: Request):


    from app.services.capital_tiers import KEY_TIERS
    return {"plan": "standard", "capital_tiers": list(KEY_TIERS), "features": []}


@router.post("/api/front/paper_account/model")
def front_bind_model(request: Request, payload: dict = Body(default_factory=dict)):
    """跟踪前校验+建账户(Vue 前端先调这个, 再调 subscriptions)。幂等。"""
    return front_add_subscription(request, payload)


@router.post("/api/front/paper_account/run")
def front_run_paper(request: Request, payload: dict = Body(default_factory=dict)):
    # 触发一次账户结算/快照(真实下单由模型信号驱动, 此处返回当前账户态)
    return {"status": "ok", "account": _account_payload(request)}
