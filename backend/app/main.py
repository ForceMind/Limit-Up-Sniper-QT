"""FastAPI 入口。"""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__, role
from app.api import (
    alerts,
    analysis,
    backtest,
    data,
    ext_data,
    financials,
    indices,
    intraday,
    kline,
    market_recap,
    monitor_rules,
    overview,
    paper,
    pipeline,
    rps,
    screener,
    signals,
    stock_analysis,
    strategy,
    watchlist,
)
from app.api import auth as auth_api
from app.api import compat as compat_api
from app.api import data_health as data_health_api
from app.api import funds as funds_api
from app.api import lhb as lhb_api
from app.api import models as models_api
from app.api import models_purge as models_purge_api
from app.api import models_runtime as models_runtime_api
from app.api import news as news_api
from app.api import qtadmin as qtadmin_api
from app.api import remote as remote_api
from app.api import settings as settings_api
from app.api.routes import router as core_router
from app.config import settings
from app.datacore import client as tf_client
from app.datacore.policy import detect_capabilities
from app.datacore.repository import DataStore, KlineRepository
from app.jobs import daily_pipeline
from app.services.quote_service import QuoteService

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "涨停狙击手 v%s starting (mode=%s)",
        __version__, tf_client.current_mode(),
    )

    # 系统日志内存缓冲(后台「系统日志」页可查, 免SSH)
    try:
        from app.services import log_buffer
        log_buffer.install()
    except Exception as e:
        logger.warning("log buffer install failed: %s", e)


    try:
        from app.services import auth as auth_service
        auth_service.bootstrap_from_env()
    except Exception as e:
        logger.warning("auth bootstrap failed: %s", e)

    # 数据层
    store = DataStore()
    repo = KlineRepository(store)
    app.state.datastore = store
    app.state.repo = repo

    # Polars 缓存预热
    repo.refresh_cache()

    # 能力探测
    capset = detect_capabilities()
    app.state.capabilities = capset
    logger.info("ready; %d capabilities active", len(capset.all()))

    # 全局行情服务
    qs = QuoteService()
    app.state.quote_service = qs
    qs.set_repo(repo)
    qs.boot_check()

    # QuoteService 需要访问 strategy_monitor 等单例
    # 先创建 strategy_monitor，再注入 app.state
    from app.strategy.monitor import StrategyMonitorService
    strategy_monitor = StrategyMonitorService()
    app.state.strategy_monitor = strategy_monitor
    qs.set_app_state(app.state)

    # 五档盘口 sealed 服务(真假涨停/跌停, 独立旁路线)
    from app.services.depth_service import DepthService
    depth_service = DepthService()
    depth_service.set_repo(repo)
    depth_service.set_app_state(app.state)
    app.state.depth_service = depth_service


    if role.runs_background():
        try:
            daily_pipeline.set_app_state(app.state)  # 供 depth_finalize job 访问 depth_service
            scheduler = daily_pipeline.start_scheduler(repo, capset)
            app.state.scheduler = scheduler
            data_health_api.register_job(scheduler, repo)   # 数据体检+状态变化告警(内部自带异常保护)
        except Exception as e:
            logger.warning("scheduler not started: %s", e)
            app.state.scheduler = None
    else:
        logger.info("APP_ROLE=%s: 不启动调度器(后台任务归 worker 进程)", role.role())
        app.state.scheduler = None

    # depth sealed: 启动补跑(当天文件不存在) + 盘中轮询(有能力时)
    if role.runs_background():
        try:
            depth_service.boot_check()
            depth_service.start_polling()
        except Exception as e:
            logger.warning("depth_service init failed: %s", e)

    # 扩展数据定时拉取
    from app.services.ext_pull import pull_scheduler
    if role.runs_background():
        pull_scheduler.start(store.data_dir)
        pull_scheduler.refresh(store.data_dir)
    app.state.pull_scheduler = pull_scheduler

    # 内置扩展表 (概念/行业): 只创建 config (含拉取配置), 不自动拉数据
    # 数据获取由用户在概念/行业页点「获取数据」手动触发 (POST /api/ext-data/presets/{id}/fetch)
    try:
        from app.services.ext_presets import ensure_builtin_presets
        await ensure_builtin_presets(store.data_dir)
    except Exception as e:
        logger.warning("内置扩展表初始化失败 (不影响启动): %s", e)

    # 财务数据 (需 Expert 套餐): 仅初始化调度器供 /api/financials/sync/* 手动同步,
    # 不启动自动调度——用户在「财务分析」页点「同步」手动拉取。
    from app.services.financial_sync import financial_scheduler
    if role.runs_background():
        financial_scheduler.start(store.data_dir, capset)
    app.state.financial_scheduler = financial_scheduler


    from app.services import job_runner
    job_runner.start(store.data_dir, app.state)


    if role.runs_background():
        from app.services.pipeline_jobs import job_store as _job_store
        _job_store.mark_orphans_interrupted()

    # 策略引擎
    from app.services.screener import ScreenerService
    from app.strategy.engine import StrategyEngine
    from app.strategy.monitor import StrategyMonitorService

    _screener_svc = ScreenerService(repo)
    strategy_dirs = [
        Path(__file__).resolve().parent / "strategy" / "builtin",
        store.data_dir / "strategies" / "custom",
        store.data_dir / "strategies" / "ai",
    ]
    from app.strategy.strategy_instances import register_instances
    strategy_engine = StrategyEngine(
        enriched_loader=_screener_svc._load_enriched_for_date,
        enriched_history_loader=_screener_svc._load_enriched_history,
        strategy_dirs=strategy_dirs,
        # AI 命名实例(base+overrides, 无 .py): 每次加载/reload 后注册, 复用基座代码
        extra_loader=lambda eng: register_instances(eng, store.data_dir),
    )
    app.state.strategy_engine = strategy_engine
    logger.info("strategy engine loaded: %d strategies", len(strategy_engine.list_strategies()))


    if role.runs_background():
        try:
            from app.services.news_sync import compact_news
            compact_news(store.data_dir)
        except Exception as _e:
            logger.warning("启动 news compaction 跳过(不影响启动): %s", _e)

        # 旧平台新闻AI数据合并(幂等): legacy_news.json → news/news(.ai).parquet
        # 用户核心方向"新闻+AI打分×因子"的回测历史起点(17天), 随每日调度累积变长。
        try:
            _seed_news = store.data_dir / "imports" / "legacy_news.json"
            if _seed_news.exists():
                import json as _j

                import polars as _pl
                _nd = store.data_dir / "news"
                _nd.mkdir(parents=True, exist_ok=True)
                _np, _ap = _nd / "news.parquet", _nd / "news_ai.parquet"
                _cur = _pl.read_parquet(_np) if _np.exists() else _pl.DataFrame()
                _has_legacy = (not _cur.is_empty()) and _cur["id"].str.starts_with("legacy:").any()
                if not _has_legacy:
                    _data = _j.loads(_seed_news.read_text(encoding="utf-8"))
                    _n_new = _pl.DataFrame(_data["news"])
                    _n_ai = _pl.DataFrame(_data["ai"])
                    if not _cur.is_empty():
                        _n_new = _pl.concat([_cur, _n_new], how="diagonal_relaxed").unique("id")
                    # 直接改写 archive 前先并 delta(否则旧 delta 会盖住播种数据)
                    from app.services.news_ai import compact_analysis as _compact_ai
                    _compact_ai(store.data_dir)
                    _cur_ai = _pl.read_parquet(_ap) if _ap.exists() else _pl.DataFrame()
                    if not _cur_ai.is_empty():
                        _n_ai = _pl.concat([_cur_ai, _n_ai], how="diagonal_relaxed").unique("news_id")
                    _n_new.write_parquet(_np)
                    _n_ai.write_parquet(_ap)
                    logger.info("旧平台新闻AI已合并: %d 快讯 + %d 分析",
                                len(_data["news"]), len(_data["ai"]))
        except Exception as _e:
            logger.warning("旧新闻数据合并失败(不影响启动): %s", _e)

    # 通用监控规则引擎: 对象本身常驻 app.state(screener.py/settings.py/monitor_rules.py
    # 等多处读它, getattr(..., None) 兜底但存在总比不存在好), 与 depth_service 同一个
    # 模式 —— 创建+挂载不分角色, 只有"启动时真的去跑一遍"分角色。
    from app.services import preferences
    from app.strategy import monitor_rules as mr_store
    from app.strategy.monitor import MonitorRuleEngine
    monitor_engine = MonitorRuleEngine()
    monitor_engine.set_strategy_engine(strategy_engine)
    monitor_engine.set_data_dir(store.data_dir)
    # 复用 ScreenerService 的历史窗口加载器 (三级缓存, 启动预计算命中 ~0ms),
    # 让声明 filter_history 的策略 (如反包) 也能在实时监控里跑选股 → 盘中触发通知。
    monitor_engine.set_history_loader(_screener_svc._load_enriched_history)
    app.state.monitor_engine = monitor_engine


    if role.runs_background():
        # 自动迁移: 把旧 strategy_monitor_ids 同步为 type=strategy 规则 (统一到监控页)
        try:
            if preferences.get_strategy_monitor_enabled():
                ids = preferences.get_strategy_monitor_ids()
                if ids:
                    names = {s.id: s.name for s in strategy_engine.list_strategies()}
                    mr_store.migrate_strategy_monitors(store.data_dir, ids, names)
                    logger.info("strategy monitor migrated: %d strategies", len(ids))
        except Exception as e:
            logger.warning("strategy monitor migration failed: %s", e)

        try:
            rules = mr_store.load_all(store.data_dir)
            monitor_engine.set_rules(rules)
            logger.info("monitor engine loaded: %d rules", monitor_engine.rule_count)
        except Exception as e:
            logger.warning("monitor engine load failed: %s", e)


    if role.is_api():
        import threading as _th
        _snap_done = _th.Event()

        def _prewarm_snapshot():
            import time as _t
            _t.sleep(2)  # 让 repo/strategy_engine 等就绪
            try:


                compat_api.warm_snapshot(app)
                logger.info("快照预热完成")
            except Exception as e:
                logger.info("快照预热跳过: %s", e)
            finally:
                _snap_done.set()
        _th.Thread(target=_prewarm_snapshot, daemon=True).start()
        # 市场页 quant 接口预热: 等快照预热结束再开始(单 worker + 2.2GB, 两个重活别叠加); QUANT_SWR=0 关闭
        from app.services import quant_swr
        if quant_swr.enabled():
            compat_api.start_quant_prewarm(app, _snap_done)


    from app.services import liveness_watchdog
    liveness_watchdog.start()
    _heartbeat_task = asyncio.create_task(liveness_watchdog.heartbeat_task())

    yield

    liveness_watchdog.stop()
    _heartbeat_task.cancel()

    if app.state.scheduler:
        app.state.scheduler.shutdown(wait=False)
    ps = getattr(app.state, "pull_scheduler", None)
    if ps:
        ps.stop()
    fsc = getattr(app.state, "financial_scheduler", None)
    if fsc:
        fsc.stop()
    qs = getattr(app.state, "quote_service", None)
    if qs:
        qs.stop()
    dsvc = getattr(app.state, "depth_service", None)
    if dsvc:
        dsvc.stop_polling()


    try:
        from app.services.pipeline_jobs import shutdown_tasks
        r = shutdown_tasks()
        if r.get("cancelled"):
            logger.info("关闭: 请求取消 %d 个活跃任务(超时未退 %d)",
                        r["cancelled"], r.get("pending", 0))
    except Exception:
        pass
    logger.info("shutdown")


app = FastAPI(
    title="涨停狙击手",
    version=__version__,
    description="涨停狙击手 — A股AI量化研究与模拟交易平台",
    lifespan=lifespan,
    **({} if settings.enable_api_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}),
)

# CORS: 允许局域网访问 (自托管场景, 放开所有来源)
# 注: allow_credentials=True 与 allow_origins=['*'] 不能共存 (浏览器规范),
# 本项目认证走 header (API Key), 不依赖 cookie, 故关闭 credentials 换取通配来源。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


_AUTH_WHITELIST_PREFIX = ("/api/auth/", "/api/remote/")   # /api/remote 用 X-API-Key 自行鉴权
_AUTH_WHITELIST_EXACT = ("/health", "/api/health")


FRONT_PUBLIC_PATHS = (
    "/api/front/session", "/api/front/public_snapshot",
    "/api/quant/ladder", "/api/quant/lhb", "/api/quant/rotation",
    "/api/quant/hot_stocks", "/api/quant/sectors", "/api/quant/sector_detail",
    "/api/quant/calendar", "/api/quant/breadth", "/api/quant/divergence",
    "/api/quant/indices", "/api/quant/market_lists",
)


async def _auth_dispatch(request: Request, call_next):
    """鉴权分派(原 auth_middleware 主体)。"""
    path = request.url.path
    # 仅 /api/ 走认证; 静态资源(前端页面/assets)放行, 由前端处理跳转
    if not path.startswith("/api/"):
        return await call_next(request)
    # 白名单放行(设密码/登录/探活本身不拦)
    if path.startswith(_AUTH_WHITELIST_PREFIX) or path in _AUTH_WHITELIST_EXACT:
        return await call_next(request)

    from app.services import auth as auth_service
    # 情况 1+2: 未设密码
    if not auth_service.is_configured():


        if auth_api._is_direct_local(request):
            return await call_next(request)
        # 公网 → 拒绝。不裸奔, 也不给公网设密码的机会(防抢占)
        return JSONResponse(
            status_code=403,
            content={
                "detail": "面板尚未初始化访问密码,请通过 SSH/本机浏览器访问以设置密码",
                "code": "NOT_INITIALIZED",
            },
        )


    authz_hdr = request.headers.get("authorization", "")
    _front_from_header = authz_hdr.lower().startswith("bearer ")
    _front_token = (authz_hdr[7:].strip() if _front_from_header
                    else request.cookies.get(auth_api.FRONT_COOKIE_NAME, ""))
    if _front_token:
        from app.services import frontend_users as _fu
        _uname, _renewed = _fu.verify_token_ex(app.state.repo.store.data_dir, _front_token)
        if _uname:
            request.state.frontend_username = _uname
            request.state.front_from_header = _front_from_header


            if _renewed and not _front_from_header:
                request.state.front_cookie_renew = _front_token

    # 情况 3: 已设密码, 检查会话
    token = request.cookies.get(auth_api.COOKIE_NAME)
    if token and auth_service.is_valid_session(token):
        return await call_next(request)

    # 前端用户域(原涨停狙击手用户终端): Bearer token 仅放行用户端 API
    if path.startswith(("/api/front/", "/api/quant/")):
        # 公开只读端点免登录(未登录预览: 快照/连板梯队/龙虎榜行情数据)
        # /api/front/session: 身份自述端点, 未登录也要能拿到"服务端说你没登录"的
        # 确定答案(回 401 就与网络故障混淆了) —— 见 compat.front_session 的注释。
        if path in FRONT_PUBLIC_PATHS:
            return await call_next(request)
        if getattr(request.state, "frontend_username", ""):   # Bearer 已在上方解析
            return await call_next(request)


    if getattr(request.state, "frontend_username", "") and \
            getattr(request.state, "front_from_header", False):
        return JSONResponse(status_code=403,
                            content={"detail": "此接口非用户端可用", "code": "SCOPE_FORBIDDEN"})
    # 未登录: 401(前端跳登录页)
    return JSONResponse(status_code=401, content={"detail": "未登录或会话已过期"})


@app.middleware("http")
async def ops_audit_middleware(request: Request, call_next):

    from app.services import ops_audit as _ops
    if not _ops.should_log_http(request.method, request.url.path):
        return await call_next(request)
    with _ops.HttpOpsTimer() as _t:
        response = await call_next(request)
    try:
        import asyncio as _aio
        _dd = app.state.repo.store.data_dir
        await _aio.to_thread(
            _ops.record, _dd,
            actor=_ops.resolve_actor(request),
            action=f"http:{request.method} {request.url.path}",
            detail={"query": _ops.sanitize_query(request.url.query), "ms": _t.ms,
                    "status": response.status_code},
            ok=response.status_code < 400,
            error=("" if response.status_code < 400
                   else f"HTTP {response.status_code}"))
    except Exception:
        pass
    return response


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """安全外壳: IP黑名单 → 鉴权分派 → 访问日志 + 反扫描计数。"""
    from app.services import security_guard

    path = request.url.path
    ip = auth_api._client_ip(request)
    data_dir = str(app.state.repo.store.data_dir) if hasattr(app.state, "repo") else ""

    # IP 黑名单(反扫描自动封禁 + 后台手动封禁)
    if data_dir and security_guard.is_banned(data_dir, ip):
        return JSONResponse(status_code=403, content={"detail": "访问受限"})

    response = await _auth_dispatch(request, call_next)


    _renew = getattr(request.state, "front_cookie_renew", "")
    if _renew:
        from app.services import frontend_users as _fu2
        response.set_cookie(
            key=auth_api.FRONT_COOKIE_NAME, value=_renew,
            max_age=_fu2.TOKEN_TTL, httponly=True,
            samesite="lax", path="/", secure=auth_api._cookie_secure(request),
        )

    # API 访问日志 + 反扫描计数(401/404 频率特征)
    if data_dir and path.startswith("/api/"):
        try:
            security_guard.note_error_response(data_dir, ip, response.status_code)
            security_guard.log_access(data_dir, {
                "ts": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                "ip": ip,
                "ua": (request.headers.get("user-agent") or "")[:200],
                "method": request.method,
                "path": path[:200],
                "status": response.status_code,
                "username": getattr(request.state, "frontend_username", ""),
            })
        except Exception:
            pass
    return response


# 路由
# core_router(/health, /api/capabilities*)不分角色注册: worker 的 docker healthcheck
# 直接打它, all/api 也需要探活与能力探测。
app.include_router(core_router)


if role.is_api():
    app.include_router(auth_api.router)
    app.include_router(kline.router)
    app.include_router(watchlist.router)
    app.include_router(screener.router)
    app.include_router(backtest.router)
    app.include_router(intraday.router)
    app.include_router(indices.router)
    app.include_router(funds_api.router)   # 基金交易模块(ETF/LOF)
    app.include_router(overview.router)
    app.include_router(paper.router)


    app.include_router(models_runtime_api.router)
    app.include_router(models_api.router)
    app.include_router(models_purge_api.router)
    app.include_router(news_api.router)
    app.include_router(lhb_api.router)
    app.include_router(remote_api.router)
    app.include_router(compat_api.router)
    app.include_router(qtadmin_api.router)
    app.include_router(analysis.router)
    app.include_router(pipeline.router)
    app.include_router(data.router)
    app.include_router(data_health_api.router)
    app.include_router(ext_data.router)
    app.include_router(financials.router)
    app.include_router(stock_analysis.router)
    app.include_router(market_recap.router)
    app.include_router(settings_api.router)
    app.include_router(strategy.router)
    app.include_router(signals.router)
    app.include_router(monitor_rules.router)
    app.include_router(alerts.router)
    app.include_router(rps.router)


# 能力门控异常 → 403(而非默认 500)
# 业务代码用 capset.require(Cap.X) 断言能力,缺失时抛 CapabilityDenied;
# 若不注册 handler 会冒泡成 500 Internal Server Error,对前端不友好且语义错误。
from app.datacore.capabilities import CapabilityDenied
from app.services.nn_resolver import PrivateModelUnavailable


@app.exception_handler(PrivateModelUnavailable)
async def _missing_private_model(request: Request, exc: PrivateModelUnavailable):
    return JSONResponse(status_code=503, content={"detail": "该操作需要已配置的模型适配器。"})


@app.exception_handler(CapabilityDenied)
async def capability_denied_handler(request: Request, exc: CapabilityDenied) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"detail": str(exc), "suggestion": exc.suggestion},
    )


_static = Path(settings.static_dir)                                    # React dist
_user_front = Path(__file__).resolve().parent.parent / "user_frontend"  # Vue 用户端(移动)
# 桌面版构建产物(vite base='/', 资源引用 /assets/*) —— 见 user_frontend_desktop/vite.config.ts
_user_front_desktop = Path(__file__).resolve().parent.parent / "user_frontend_desktop" / "dist"
_NO_STORE = {"Cache-Control": "no-store, must-revalidate"}

if _user_front.exists() and (_user_front / "static").exists():
    app.mount("/static", StaticFiles(directory=_user_front / "static"), name="user-static")

if _user_front_desktop.exists() and (_user_front_desktop / "assets").exists():
    # 桌面版资源挂 /assets(纯 JS/CSS 无敏感), 与 React 的 /admin/assets 各走各的。
    # 必须在下面的 catch-all `user_spa` 之前注册: Starlette 按注册顺序匹配, 晚注册
    # 就会被 `/{full_path:path}` 抢先吃掉。
    app.mount("/assets", StaticFiles(directory=_user_front_desktop / "assets"),
              name="desktop-assets")

if _static.exists() and (_static / "assets").exists():
    # React 资源挂 /admin/assets(vite base=/admin/ 产出的引用路径; 纯JS/CSS无敏感,
    # 页面入口路径由 admin_path 控制, 见下)
    app.mount("/admin/assets", StaticFiles(directory=_static / "assets"), name="admin-assets")


def _current_admin_path() -> str:
    """后台入口路径(可在设置改+一键随机, 防扫描)。默认 admin。"""
    try:
        from app import secrets_store
        p = str(secrets_store.load().get("admin_path") or "").strip().strip("/")
        return p or "admin"
    except Exception:
        return "admin"


from fastapi.responses import HTMLResponse


def _serve_admin_index(base: str):
    """serve 管理后台 index.html, 注入动态 basename(React Router 运行时读取)。"""
    index = _static / "index.html"
    if not index.exists():
        return {"error": "admin frontend not built"}
    html = index.read_text(encoding="utf-8")
    inject = f"<script>window.__ADMIN_BASE__='/{base}'</script>"
    html = html.replace("</head>", inject + "</head>", 1)
    if base != "admin":
        html = html.replace("/admin/favicon", f"/{base}/favicon")   # assets 引用保持 /admin/assets(有独立mount)
    return HTMLResponse(html, headers=_NO_STORE)


_MOBILE_UA_RE = re.compile(
    r"Android|iPhone|iPod|iPad|Mobile|Windows\s?Phone|BlackBerry|BB10|"
    r"Opera\s?Mini|IEMobile|webOS|Kindle|Silk",
    re.I,
)


_BROWSER_UA_HINT = "mozilla"

_desktop_missing_warned = False


def is_desktop_ua(ua: str) -> bool:
    """UA 是否判为**桌面浏览器**。判不出来一律 False(按移动处理, 见上方说明)。"""
    ua = (ua or "").strip()
    if not ua:
        return False
    if _MOBILE_UA_RE.search(ua):
        return False
    return _BROWSER_UA_HINT in ua.lower()


def _serve_desktop_index():
    '桌面版入口'
    global _desktop_missing_warned
    index = _user_front_desktop / "index.html"
    if not index.exists():
        if not _desktop_missing_warned:
            _desktop_missing_warned = True
            logger.warning(
                "桌面版未构建(%s 不存在), 桌面 UA 回落移动端页面。"
                "构建: cd backend/user_frontend_desktop && pnpm install && pnpm build",
                index,
            )
        return None
    return HTMLResponse(index.read_text(encoding="utf-8"), headers=_NO_STORE)


@app.get("/", include_in_schema=False)
@app.get("/{full_path:path}", include_in_schema=False)
def user_spa(request: Request, full_path: str = ""):
    """三前端分派: /{admin_path}/* → 管理后台(React); 其余按 UA → 桌面版 / 移动端。

    admin_path 可自定义(设置页, 一键随机), 非默认时访问 /admin 返回用户端(隐匿入口)。
    """
    ap = _current_admin_path()
    if full_path == ap or full_path.startswith(ap + "/"):
        rest = full_path[len(ap):].lstrip("/")
        if rest:
            f = (_static / rest).resolve()
            if f.is_file() and _static.resolve() in f.parents:   # 真实文件(favicon等), 防穿越
                return FileResponse(f)
        return _serve_admin_index(ap)
    # 桌面设备 → PC 桌面版(未构建则往下走, 回落移动端)
    if is_desktop_ua(request.headers.get("user-agent", "")):
        if full_path:
            f = (_user_front_desktop / full_path).resolve()
            if f.is_file() and _user_front_desktop.resolve() in f.parents:  # 真实文件, 防穿越
                return FileResponse(f)
        # 其余任意路径都回 index.html: 桌面版用 history 路由, /positions 这类深链
        # 刷新后必须仍然拿到应用入口(见 user_frontend_desktop/src/router/index.ts)
        desktop = _serve_desktop_index()
        if desktop is not None:
            return desktop
    # 默认 admin 路径仅在未自定义时生效; 自定义后 /admin 隐匿(照常回用户端)
    user_index = _user_front / "index.html"
    if user_index.exists():

        html = user_index.read_text(encoding="utf-8").replace("%%APP_VERSION%%", __version__)
        return HTMLResponse(html, headers=_NO_STORE)
    if ap == "admin":
        return _serve_admin_index("admin")
    return {"error": "frontend not built"}
