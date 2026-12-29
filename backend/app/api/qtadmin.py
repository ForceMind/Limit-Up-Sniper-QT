'后台用户管理 API — 涨停狙击手管理端'
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query, Request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/qtadmin", tags=["qtadmin"])


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.repo.store.data_dir)


@router.get("/users")
def users(request: Request):
    '用户列表 + 每个用户收集的信息(注册/登录 IP/UA/历史)+ 跟踪模型 + 账户资产'
    from app.api.qtadmin_users import attach_follow_and_account
    from app.services import frontend_users
    from app.services.model_runner import load_follows

    dd = _data_dir(request)
    items = frontend_users.list_users(str(dd))
    follows = load_follows(dd)
    attach_follow_and_account(request, dd, items, follows)
    return {"items": items, "total": len(items)}


@router.post("/users/{username}/ban")
def ban_user(request: Request, username: str, payload: dict = Body(default_factory=dict)):
    """封禁/解封用户(封禁即刻吊销其登录态)。"""
    from app.services import frontend_users
    banned = bool(payload.get("banned", True))
    result = frontend_users.set_banned(str(_data_dir(request)), username, banned)
    if result.get("status") != "ok":
        raise HTTPException(status_code=404, detail=result.get("reason", "失败"))
    return result


@router.post("/users/{username}/reset_password")
def reset_user_password(request: Request, username: str, payload: dict = Body(default_factory=dict)):
    """重置前端用户登录密码(自定义或随机)。随机时返回明文供管理员转交。

    body: {new_password?: "..."} —— 缺省/空 = 随机生成。重置即吊销该用户全部 token。
    """
    from app.services import frontend_users
    new_pw = payload.get("new_password")
    result = frontend_users.set_password(str(_data_dir(request)), username, new_pw)
    if result.get("status") != "ok":
        raise HTTPException(status_code=400, detail=result.get("reason", "失败"))
    return result


@router.get("/access_log")
def access_log(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ip: str = Query(default=""),
    username: str = Query(default=""),
    status: str = Query(default="", description='2xx/4xx/5xx 或精确码如 401'),
    path_kw: str = Query(default="", description="路径包含关键词"),
):
    """API 访问日志(分页, 最新在前, 按 IP/用户/状态/路径过滤)。"""
    from app.services.security_guard import read_access_log
    return read_access_log(_data_dir(request), limit=limit, offset=offset,
                           ip=ip, username=username, status=status, path_kw=path_kw)


@router.get("/banned_ips")
def banned_ips(request: Request):
    from app.services.security_guard import load_banned
    banned = load_banned(_data_dir(request))
    return {"items": [{"ip": ip, **info} for ip, info in banned.items()]}


@router.post("/ip_ban")
def ip_ban(request: Request, payload: dict = Body(default_factory=dict)):
    from app.services.security_guard import ban_ip
    ip = str(payload.get("ip") or "").strip()
    if not ip:
        raise HTTPException(status_code=400, detail="缺少 ip")
    hours = float(payload.get("hours", 0) or 0)   # 0 = 永久
    info = ban_ip(_data_dir(request), ip, reason=str(payload.get("reason") or "manual"), hours=hours)
    return {"status": "ok", "ip": ip, **info}


@router.post("/ip_unban")
def ip_unban(request: Request, payload: dict = Body(default_factory=dict)):
    from app.services.security_guard import unban_ip
    ip = str(payload.get("ip") or "").strip()
    ok = unban_ip(_data_dir(request), ip)
    return {"status": "ok" if ok else "not_found", "ip": ip}


@router.get("/loop_audit")
def loop_audit(request: Request):
    """闭环审计(对齐旧产品"闭环控制"): 新闻→AI→行情→模型→上架→模拟交易 各环就绪度。"""
    import polars as pl

    from app.services.model_runner import load_follows
    from app.services.quant_models import ModelStore

    dd = _data_dir(request)
    repo = request.app.state.repo

    def _pq(p):
        try:
            return pl.read_parquet(p) if p.exists() else pl.DataFrame()
        except Exception:
            return pl.DataFrame()

    from app.services.news_sync import load_news as _ln
    news = _ln(dd)
    from app.services.news_ai import load_analysis as _la
    ai = _la(dd)          # 唯一读出口(archive+delta)
    lhb = _pq(dd / "lhb" / "lhb.parquet")
    try:
        kline_rows = repo.execute_one("SELECT COUNT(*), MAX(date) FROM kline_daily")
    except Exception:
        kline_rows = (0, None)
    store = ModelStore(dd)
    models = store.list()
    listed = [m for m in models if m.listed]
    actions_dir = dd / "model_actions"
    has_actions = actions_dir.exists() and any(actions_dir.glob("*.jsonl"))
    stages = {
        "news": {"ok": news.height > 0, "count": news.height,
                 "latest": str(news["time"].max()) if news.height else ""},
        "ai_analysis": {"ok": ai.height > 0, "count": ai.height},
        "market_daily": {"ok": bool(kline_rows[0]), "rows": kline_rows[0], "latest": str(kline_rows[1] or "")},
        "lhb": {"ok": lhb.height > 0, "count": lhb.height},
        "models": {"ok": len(models) > 0, "total": len(models), "listed": len(listed)},
        "paper_trading": {"ok": bool(listed) and has_actions, "listed_running": len(listed),
                          "has_trade_actions": has_actions},
        "followers": {"ok": True, "count": len(load_follows(dd))},
    }
    hard = ["news", "market_daily", "models"]
    full_loop_ready = all(stages[k]["ok"] for k in hard) and stages["paper_trading"]["ok"]
    return {"full_loop_ready": full_loop_ready, "stages": stages,
            "hint": "" if full_loop_ready else "缺口: " + ",".join(
                k for k, v in stages.items() if not v["ok"])}


@router.get("/universe")
def get_universe(request: Request):

    from app.services import universe
    dd = _data_dir(request)
    cfg = universe.load(dd)
    # 实时计数(用 instruments 维表, 让用户保存前看清影响面)
    counts = {"monitor": 0, "tradable": 0, "total": 0}
    try:
        rows = request.app.state.repo.execute_all(
            "SELECT DISTINCT symbol FROM instruments")
        for (sym,) in rows:
            counts["total"] += 1
            if universe.in_monitor(sym, cfg):
                counts["monitor"] += 1
                if universe.in_tradable(sym, cfg):
                    counts["tradable"] += 1
    except Exception as e:
        logger.debug("范围计数失败: %s", e)
    return {"config": cfg, "counts": counts,
            "audit": universe.audit_log(dd, limit=10),
            "boards": {"sh_main": "沪市主板", "sz_main": "深市主板", "gem": "创业板",
                       "star": "科创板", "bse": "北交所"},
            "asset_types": {"stock": "股票", "etf": "ETF", "fund": "基金", "bond": "债券"}}


@router.post("/universe")
def set_universe(request: Request, payload: dict = Body(default_factory=dict)):
    """保存范围配置。收窄即时; 放宽需 confirm=true(会返回 need_confirm + 放宽项)。"""
    from app.services import universe
    cfg = payload.get("config") or {}
    actor = getattr(request.state, "admin_username", "") or "admin"
    res = universe.save(_data_dir(request), cfg, actor=actor,
                        confirm=bool(payload.get("confirm")))
    if res.get("status") == "invalid":
        raise HTTPException(status_code=400, detail="; ".join(res.get("errors", [])))
    return res


@router.get("/ai_pricing")
def ai_pricing(request: Request):

    from app.services.ai_audit import get_pricing
    return get_pricing(_data_dir(request))


@router.post("/ai_pricing")
def set_ai_pricing(request: Request, payload: dict = Body(default_factory=dict)):
    '设置计价'
    from app.services.ai_audit import set_pricing
    return set_pricing(_data_dir(request), payload.get("models") or {})


@router.get("/ai_cost_settings")
def ai_cost_settings(request: Request):
    'AI 成本控制设置(额度上限 + 峰谷开关/时段)'
    from app.services.preferences import get_ai_cost_settings
    return get_ai_cost_settings()


@router.post("/ai_cost_settings")
def set_ai_cost_settings_api(request: Request, payload: dict = Body(default_factory=dict)):

    from app.services.preferences import set_ai_cost_settings
    try:
        return set_ai_cost_settings(payload.get("values") or payload)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.get("/ai_budget")
def ai_budget_status(request: Request):

    from app.services import ai_budget
    return ai_budget.status(_data_dir(request))


@router.get("/ai_audit")
def ai_audit(request: Request,
             limit: int = Query(default=50, ge=1, le=200),
             offset: int = Query(default=0, ge=0),
             purpose: str = Query(default=""),
             function: str = Query(default=""),
             month: str = Query(default="")):
    """AI 调用审计(需求⑨): 每次调AI的原因/功能/时间/token/预计花费, 分页+筛选+汇总。"""
    from app.services import ai_audit as _aud
    return _aud.read(_data_dir(request), limit=limit, offset=offset,
                     purpose=purpose, function=function, month=month)


@router.get("/ai_cache")
def ai_cache_list(request: Request, limit: int = Query(default=100, ge=1, le=500)):
    """AI 响应缓存查看(省钱): 列已缓存的AI结果(龙虎榜复盘等), 相同请求命中缓存不重复花钱。"""
    from app.services import ai_cache as _c
    dd = _data_dir(request)
    return {"items": _c.list_entries(dd, limit=limit), "stats": _c.stats(dd)}


@router.get("/ai_cache/{key}")
def ai_cache_detail(request: Request, key: str):
    from app.services import ai_cache as _c
    e = _c.get_entry(_data_dir(request), key)
    if not e:
        raise HTTPException(status_code=404, detail="缓存不存在")
    return e


@router.delete("/ai_cache/{key}")
def ai_cache_delete(request: Request, key: str):
    from app.services import ai_cache as _c
    return {"deleted": _c.delete(_data_dir(request), key)}


@router.post("/ai_cache/clear")
def ai_cache_clear(request: Request):
    from app.services import ai_cache as _c
    return {"cleared": _c.clear(_data_dir(request))}


@router.get("/system_logs")
def system_logs(request: Request,
                limit: int = Query(default=100, ge=1, le=500),
                offset: int = Query(default=0, ge=0),
                level: str = Query(default=""),
                keyword: str = Query(default=""),
                category: str = Query(default="")):
    """系统日志(需求⑨): 内存环形缓冲最近日志, 分页+级别/分类/关键字筛选。"""
    from app.services import log_buffer
    return log_buffer.read(limit=limit, offset=offset, level=level, keyword=keyword, category=category)


@router.get("/risk_rejections")
def risk_rejections(request: Request,
                    limit: int = Query(default=100, ge=1, le=500),
                    offset: int = Query(default=0, ge=0),
                    account: str = Query(default=""),
                    q: str = Query(default=""),
                    date: str = Query(default="")):
    '风控拒单流水(RiskGateway逐单风控的拒单记录, 拒单必有明确原因)'
    from app.services.risk_gateway import read_rejections
    from app.services.stock_names import heal_names
    dd = _data_dir(request)
    if q:


        all_res = read_rejections(dd, limit=10_000, offset=0, account=account, date=date)
        items_all = all_res.get("items") or []
        _label_accounts(request, items_all)
        heal_names(request.app.state.repo, items_all)
        ql = q.strip().lower()
        matched = [r for r in items_all if ql in str(r.get("code") or "").lower()
                  or ql in str(r.get("name") or "").lower()]
        return {"items": matched[offset:offset + limit], "total": len(matched)}
    res = read_rejections(dd, limit=limit, offset=offset, account=account, date=date)
    items = res.get("items") or []
    _label_accounts(request, items)
    heal_names(request.app.state.repo, items)
    return res


def _label_accounts(request: Request, rows: list) -> None:
    """给含 account 字段的流水行补 account_label/account_sub(就地修改)。

    model_<id> → 模型名(小字=账户ID); user_<name>_<model_id> → 用户名·跟随模型名。
    """
    try:
        from app.services.quant_models import ModelStore
        names = {m.id: m.name for m in ModelStore(_data_dir(request)).list()}
    except Exception:
        names = {}
    for r in rows:
        acc = str(r.get("account") or r.get("account_id") or "")
        label, sub = acc, ""
        if acc.startswith("model_"):
            mid = acc[6:]
            label, sub = names.get(mid, mid), f"模型账户 {mid}"
        elif acc.startswith("user_"):
            rest = acc[5:]
            hit = False
            for mid, nm in names.items():
                if rest.endswith("_" + mid):
                    label = f"{rest[:-len(mid) - 1]} · 跟随{nm}"
                    sub = f"用户账户 {acc}"
                    hit = True
                    break
            if not hit:
                label, sub = rest, f"用户账户 {acc}"
        r["account_label"] = label
        r["account_sub"] = sub


@router.get("/cash_flow")
def cash_flow(request: Request, account_id: str = Query(default=""),
              limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
              q: str = Query(default=""), date: str = Query(default=""),
              side: str = Query(default="")):
    '资金流水: 模拟盘账户的买卖现金变动明细(含费用)'
    import json as _json
    import re as _re

    from app.services.safe_ids import UnsafeEntityId, safe_entity_file
    from app.services.trade_reversal import excluded_trade_ids
    dd = _data_dir(request)
    paper = dd / "paper"
    rows = []
    if account_id:


        try:
            files = [safe_entity_file(
                paper, account_id, entity_name="account_id",
                id_re=_re.compile(r"^[\w-]{1,128}$"),
            )]
        except UnsafeEntityId as e:
            logger.warning("拒绝按非法 account_id 读取资金流水: %s", e)
            files = []
    else:
        files = list(paper.glob("model_*.json")) if paper.exists() else []
    _q = (q or "").strip().lower()
    _side = (side or "").strip().upper()
    for f in files:
        if not f.exists():
            continue
        try:
            st = _json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        acc = f.stem
        _trades = st.get("trades", [])


        _excluded = excluded_trade_ids(_trades)
        for t in _trades:
            if _excluded and str(t.get("source_action_id") or "") in _excluded:
                continue
            if date and str(t.get("date") or "") != date:
                continue
            if _side and str(t.get("side") or "").upper() != _side:
                continue
            if _q and _q not in (str(t.get("code") or "") + str(t.get("name") or "")).lower():
                continue
            rows.append({"account": acc, **t})


    rows.sort(key=lambda x: (str(x.get("date", "")), str(x.get("time", ""))), reverse=True)
    page = rows[offset:offset + limit]
    _label_accounts(request, page)
    return {"items": page, "total": len(rows)}


@router.get("/decision_models")
def decision_models(request: Request):

    from app.services.decision_log import list_decision_models
    return {"items": list_decision_models(_data_dir(request))}


@router.get("/decision_dates")
def decision_dates(request: Request, model_id: str = Query(default="")):
    """该模型(或全部)有决策记录的日期列表(升序), 供日期选择器只列有数据的日子。"""
    from app.services.decision_log import list_decision_dates
    return {"model_id": model_id, "dates": list_decision_dates(_data_dir(request), model_id)}


@router.get("/decisions")
def decisions(request: Request,
              limit: int = Query(default=100, ge=1, le=500),
              offset: int = Query(default=0, ge=0),
              date: str = Query(default=""),
              model_id: str = Query(default=""),
              decision: str = Query(default="")):
    """模型决策审计流水(决策透视页): 每笔终局买/拒/超时及完整依据(特征/score/阈值)。"""
    from app.services.decision_log import read_decisions
    from app.services.stock_names import heal_names
    out = read_decisions(_data_dir(request), limit=limit, offset=offset,
                         date=date, model_id=model_id, decision=decision)


    heal_names(request.app.state.repo, out.get("items") or [])
    return out


@router.get("/decisions/daily")
def decisions_daily(request: Request, days: int = Query(default=30, ge=1, le=180)):

    from app.services.decision_log import daily_stats
    return daily_stats(_data_dir(request), days=days)


@router.get("/decision_explain")
def decision_explain(request: Request, rec_id: str = Query(default="")):
    """单笔决策解剖(GBDT): 回放记录里的特征 → 每棵树贡献/求和/sigmoid/阈值对比。"""
    from app.services.decision_log import get_decision
    from app.services.gbdt_model import load_cached
    from app.services.quant_models import ModelStore
    dd = _data_dir(request)
    rec = get_decision(dd, rec_id)
    if not rec:
        raise HTTPException(status_code=404, detail="决策记录不存在")
    from app.services.stock_names import heal_names
    heal_names(request.app.state.repo, [rec])   # 与流水同口径: 读取时补股票名
    out = {"record": rec}
    if rec.get("model_kind") == "gbdt" and rec.get("features"):
        m = ModelStore(dd).get(rec.get("model_id", ""))
        if m and (m.genome.params or {}).get("model_kind") == "gbdt":
            try:
                gm = load_cached(m.id, m.genome.params)
                out["explain"] = gm.explain(rec["features"])
            except Exception as e:
                out["explain_error"] = str(e)[:120]
    return out


@router.get("/model_structure")
def model_structure(request: Request, model_id: str = Query(default="")):

    if model_id == "bar_nn":
        # 仅展示操作者提供的本地报告。
        import json as _json
        rp = _data_dir(request) / "nn_research.json"
        try:
            research = _json.loads(rp.read_text(encoding="utf-8"))
            if not isinstance(research, dict):
                raise ValueError("报告应为 JSON 对象")
        except FileNotFoundError:
            return {"kind": "nn_research", "name": "模型研究看板",
                    "available": False, "layers": [], "results": {},
                    "note": "未配置模型研究报告，请先导入本地研究报告。"}
        except (OSError, ValueError) as e:
            logger.warning("nn_research.json 读取失败: %s", e)
            raise HTTPException(status_code=500, detail="本地研究报告读取失败，请检查文件格式和权限") from e
        return {"kind": "nn_research_full", "name": "模型研究看板", **research}
    from app.services.quant_models import ModelStore
    m = ModelStore(_data_dir(request)).get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    from app.services.quant_models import is_external_rebalance_model
    p = m.genome.params or {}
    if is_external_rebalance_model(m):


        res = model_structure(request, model_id="bar_nn")
        res["name"] = m.name
        res["capital_tier"] = m.initial_capital
        res["portfolio_params"] = {"in_rank": p.get("in_rank"),
                                   "out_rank": p.get("out_rank")}
        return res
    if p.get("model_kind") == "gbdt":
        tp = p.get("tree_pack") or {}
        return {"kind": "gbdt", "name": m.name, "n_trees": len(tp.get("trees") or []),
                "features": p.get("features") or [], "cat_map": p.get("cat_map") or {},
                "score_threshold": p.get("score_threshold"),
                "trained_at": p.get("trained_at"), "trees": tp.get("trees") or []}
    return {"kind": "genetic", "name": m.name, "strategy_id": m.genome.strategy_id,
            "params": {k: v for k, v in p.items() if k != "tree_pack"},
            "max_positions": m.genome.max_positions}


_DATE_RE = None


def _safe_hist_path(dd: Path, date: str) -> Path | None:

    global _DATE_RE
    import re as _re
    if _DATE_RE is None:
        _DATE_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if not _DATE_RE.match(date):
        return None
    base = (dd / "nn_neurons_hist").resolve()
    p = (base / f"{date}.json").resolve()
    if p.parent != base:
        return None
    return p


@router.get("/nn_neurons")
def nn_neurons(request: Request, date: str = Query(default="")):
    """神经元透视数据(可按日回溯): date=YYYY-MM-DD 读归档, 空=最新。"""
    import json as _json
    dd = _data_dir(request)
    if date:
        p = _safe_hist_path(dd, date)
        if p is None:
            raise HTTPException(status_code=400, detail="date 非法(需 YYYY-MM-DD)")
    else:
        p = dd / "nn_neurons.json"
    if not p.exists():
        return {"stocks": [], "note": f"{'该日期无归档' if date else '神经元数据未推送'}"}
    try:
        return _json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取失败: {str(e)[:80]}") from e


@router.get("/nn_neurons_dates")
def nn_neurons_dates(request: Request):
    """神经元归档可用日期列表(回溯选择器)。"""
    hist = _data_dir(request) / "nn_neurons_hist"
    if not hist.exists():
        return {"dates": []}
    return {"dates": sorted((f.stem for f in hist.glob("*.json")), reverse=True)[:60]}


_NETWORK_ID_PREFIX = "net_"


def _require_network(request: Request, network_id: str) -> str:
    '校验 network_id 落在**网络命名空间**里(必须 `net_` 前缀), 不是就 400'
    if not network_id:
        raise HTTPException(status_code=400, detail="缺少 network_id")
    if not network_id.startswith(_NETWORK_ID_PREFIX):
        raise HTTPException(
            status_code=400,
            detail=f"network_id 非法: {network_id!r} —— 这里要的是**网络id**"
                   f"(形如 net_xxx, 走 /nn_networks 取), 不是 model_id。"
                   f"网络级实时数据不属于任何单个资金档模型。")
    return network_id


def _attach_names(request: Request, rows: list) -> None:

    if not rows:
        return
    try:
        from app.services.stock_names import resolve_stock_names
        codes = {str(r.get("symbol") or "").split(".")[-1] for r in rows if isinstance(r, dict)}
        codes.discard("")
        if not codes:
            return
        names = resolve_stock_names(request.app.state.repo, sorted(codes))
        for r in rows:
            if isinstance(r, dict):
                r["name"] = names.get(str(r.get("symbol") or "").split(".")[-1], "")
    except Exception:
        logger.debug("打分行补名失败(不阻断)", exc_info=True)


@router.get("/nn_daily_scores_dates")
def nn_daily_scores_dates(request: Request, model_id: str = Query(default="")):

    from app.services.bar_nn_server import list_daily_score_dates
    from app.services.quant_models import ModelStore
    dd = _data_dir(request)
    if not model_id or not ModelStore(dd).get(model_id):
        raise HTTPException(status_code=404, detail="模型不存在")
    return {"model_id": model_id, "dates": list_daily_score_dates(dd, model_id)}


@router.get("/nn_daily_scores")
def nn_daily_scores(request: Request, model_id: str = Query(default=""),
                    date: str = Query(default=""), q: str = Query(default=""),
                    limit: int = Query(default=100, ge=1, le=2000),
                    offset: int = Query(default=0, ge=0)):
    """NN 全市场每日打分明细(单日, 按 rank 排好): 支持 symbol 模糊筛选 + 分页
    (列表页硬标准: 前端渲染表头, 这里只给筛选/分页后的数据切片)。date 缺省=最新一份。"""
    from app.services.bar_nn_server import load_daily_scores
    from app.services.quant_models import ModelStore
    dd = _data_dir(request)
    if not model_id or not ModelStore(dd).get(model_id):
        raise HTTPException(status_code=404, detail="模型不存在")
    res = load_daily_scores(dd, model_id, date)
    if res["status"] != "ok":
        return {"model_id": model_id, **res}
    df = res["df"]
    if q:
        df = df.filter(df["symbol"].str.to_lowercase().str.contains(q.strip().lower(), literal=True))
    total = df.height
    page = df.sort("rank").slice(offset, limit)
    items = page.to_dicts()
    _attach_names(request, items)


    return {"model_id": model_id, "day": res["day"], "scored_at": res.get("scored_at", ""),
            "total": total, "items": items}


@router.get("/nn_live_scores_times")
def nn_live_scores_times(request: Request, network_id: str = Query(default=""),
                         date: str = Query(default="")):

    from datetime import date as _date

    from app.services.bar_nn_server import list_live_score_times
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    return {"network_id": network_id, "day": day,
            "times": list_live_score_times(dd, network_id, day)}


@router.get("/nn_live_scores_days")
def nn_live_scores_days(request: Request, network_id: str = Query(default="")):
    '该网络**有实时快照的日期**列表(升序), 供全市场打分页的日期选择器只列真有'
    from app.services.bar_nn_server import LIVE_KEEP_DAYS, list_live_score_days
    dd = _data_dir(request)
    _require_network(request, network_id)
    return {"network_id": network_id, "days": list_live_score_days(dd, network_id),
            "keep_days": LIVE_KEEP_DAYS}


@router.get("/nn_live_scores")
def nn_live_scores(request: Request, network_id: str = Query(default=""),
                   date: str = Query(default=""), time: str = Query(default=""),
                   q: str = Query(default=""),
                   limit: int = Query(default=100, ge=1, le=2000),
                   offset: int = Query(default=0, ge=0)):
    'NN实时打分明细(某日某时间点, 缺省=今天最新一份): 与 nn_daily_scores 同一套'
    from datetime import date as _date

    from app.services.bar_nn_server import load_live_scores
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    res = load_live_scores(dd, network_id, day, time)
    if res["status"] != "ok":
        return {"network_id": network_id, **res}
    df = res["df"]
    if q:
        df = df.filter(df["symbol"].str.to_lowercase().str.contains(q.strip().lower(), literal=True))
    total = df.height
    page = df.sort("rank").slice(offset, limit)
    items = page.to_dicts()
    _attach_names(request, items)
    return {"network_id": network_id, "day": res["day"], "time": res["time"],
            "total": total, "items": items}


@router.get("/nn_networks")
def nn_networks(request: Request):

    from app.services.bar_nn_server import list_nn_networks
    from app.services.quant_models import ModelStore
    dd = _data_dir(request)
    return {"networks": list_nn_networks(dd, ModelStore(dd))}


@router.get("/nn_symbol_daily_history")
def nn_symbol_daily_history(request: Request, network_id: str = Query(default=""),
                            symbol: str = Query(default=""),
                            days: int = Query(default=60, ge=5, le=250)):

    from app.services.bar_nn_server import list_nn_networks, symbol_daily_history
    _require_network(request, network_id)
    sym = str(symbol or "").strip()
    if not sym:
        raise HTTPException(status_code=400, detail="缺少 symbol")
    dd = _data_dir(request)
    from app.services.quant_models import ModelStore
    nets = list_nn_networks(dd, ModelStore(dd))
    hit = next((n for n in nets if n["network_id"] == network_id), None)
    if not hit or not hit.get("model_ids"):
        raise HTTPException(status_code=404, detail="网络不存在或当前没有在跑的模型")
    # 取该网络下 id 最小的模型(与 network_id_of 的代表模型口径一致, 稳定不抖)
    mid = sorted(hit["model_ids"])[0]
    return {"network_id": network_id, "model_id": mid,
            **symbol_daily_history(dd, mid, sym, days=days)}


@router.get("/nn_live_scores_timeline")
def nn_live_scores_timeline(request: Request, network_id: str = Query(default=""),
                            date: str = Query(default=""),
                            top_n: int = Query(default=20, ge=1, le=200)):

    from datetime import date as _date

    from app.services.bar_nn_server import live_scores_timeline
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    out = live_scores_timeline(dd, network_id, day, top_n=top_n)
    for fr in out.get("frames", []):
        _attach_names(request, fr.get("top") or [])
    return {"network_id": network_id, **out}


@router.get("/nn_live_neurons_times")
def nn_live_neurons_times(request: Request, network_id: str = Query(default=""),
                          date: str = Query(default="")):

    from datetime import date as _date

    from app.services.bar_nn_live_neurons import list_live_neuron_times
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    return {"network_id": network_id, "day": day,
            "times": list_live_neuron_times(dd, network_id, day)}


@router.get("/nn_live_neurons_timeline")
def nn_live_neurons_timeline(request: Request, network_id: str = Query(default=""),
                             date: str = Query(default="")):

    from datetime import date as _date

    from app.services.bar_nn_live_neurons import live_neurons_timeline
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    return {"network_id": network_id, **live_neurons_timeline(dd, network_id, day)}


@router.get("/nn_live_neurons")
def nn_live_neurons(request: Request, network_id: str = Query(default=""),
                    date: str = Query(default=""), time: str = Query(default="")):
    '实时神经元透视明细(某日某时间点, 缺省=今天最新一份)'
    from datetime import date as _date

    from app.services.bar_nn_live_neurons import load_live_neurons
    dd = _data_dir(request)
    _require_network(request, network_id)
    day = date or _date.today().isoformat()
    return {"network_id": network_id, **load_live_neurons(dd, network_id, day, time)}


@router.get("/market_gate")
def market_gate(request: Request):

    from app.services.market_state import get_state
    return get_state(request.app.state.repo, _data_dir(request))


@router.get("/nn_daily_history")
def nn_daily_history(request: Request):

    import json as _json
    p = _data_dir(request) / "nn_daily_history.json"
    if not p.exists():
        return {"days": [], "note": "未导入本地回放数据"}
    try:
        data = _json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取失败: {str(e)[:80]}") from e
    # 补股票名(sym=EX.CODE → code → name, 走维表单一真源)
    try:
        from app.services.stock_names import resolve_stock_names
        codes = sorted({t["sym"].split(".")[-1] for d in data.get("days", [])
                        for t in d.get("targets", [])})
        names = resolve_stock_names(request.app.state.repo, codes) if codes else {}
        for d in data.get("days", []):
            for t in d.get("targets", []):
                t["name"] = names.get(t["sym"].split(".")[-1], "")
    except Exception:
        logger.debug("nn_daily_history 补名失败", exc_info=True)
    return data
