'量化模型库 API — 涨停狙击手核心支柱'
from __future__ import annotations

import logging
from datetime import UTC, date, timedelta

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.services.quant_models import (
    ModelStore,
    ModelVersionConflict,
    QuantModel,
    evaluate_model,
    evaluation_failed,
    is_intraday_model,
    runs_daily_strategy,
    seed_models,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/models", tags=["models"])

_EVAL_DEFAULT_DAYS = 365


def _store(request: Request) -> ModelStore:
    return ModelStore(request.app.state.repo.store.data_dir)


def _save_or_409(store: ModelStore, m: QuantModel) -> QuantModel:
    '状态类端点(上下架/归档/绑定)的落盘: 并发冲突 → 409 而不是 500'
    try:
        return store.save(m)
    except ModelVersionConflict as e:
        raise HTTPException(status_code=409, detail=f"{e}") from None


def _backtest_service(request: Request):
    from app.backtest.engine import BacktestEngine
    from app.backtest.strategy import StrategyBacktestService

    engine = BacktestEngine(request.app.state.repo)
    return StrategyBacktestService(engine, request.app.state.strategy_engine)


@router.get("")
def list_models(request: Request, status: str = Query(default="")):
    '模型列表'
    import json as _json
    from pathlib import Path as _Path

    from app.api.compat import _last_prices
    from app.services.live_metrics import compute
    store = _store(request)
    models = store.list(status=status or None)
    dd = request.app.state.repo.store.data_dir


    codes: set[str] = set()
    for m in models:
        p = _Path(dd) / "paper" / f"model_{m.id}.json"
        if not p.exists():
            continue
        try:
            codes.update((_json.loads(p.read_text(encoding="utf-8")).get("positions")
                          or {}).keys())
        except Exception:
            continue
    lp = _last_prices(request, sorted(codes)) if codes else {}
    from app.services.cost_caliber import describe as _caliber
    out = []
    for m in models:
        j = m.to_json()
        try:
            lm = compute(dd, m, last_prices=lp)
            j["live_metrics"] = lm if lm.get("has_live") else None
        except Exception:
            j["live_metrics"] = None


        try:
            j["cost_caliber"] = _caliber(m)
        except Exception:
            j["cost_caliber"] = None
        j["dsr_applicable"] = runs_daily_strategy(m)   # 盘中/外部调仓模型不走日线回测, 算不出 DSR
        out.append(j)
    from app.services.trade_calendar import market_holidays
    return {"models": out, "market_holidays": market_holidays(dd)}


@router.get("/accounts")
def model_accounts(request: Request):
    '上架模型交易总览: 各模型模拟盘账户实况(交易页「模型交易」tab 数据源)'
    from datetime import date as _d

    from app.services import equity_snapshot
    from app.services.paper_account import PaperAccount

    store = _store(request)
    repo = request.app.state.repo
    listed = [m for m in store.list() if m.listed]
    # 汇总所有持仓代码一次查价
    accs = {}
    codes: set[str] = set()
    dd = repo.store.data_dir
    for m in listed:
        acc = PaperAccount(dd, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
        accs[m.id] = acc
        codes.update(acc.state.get("positions", {}).keys())
    prices: dict[str, float] = {}
    if codes:
        ph = ",".join(f"'{c}'" for c in codes)
        try:
            rows = repo.execute_all(
                f"""SELECT symbol, close FROM (
                      SELECT symbol, close,
                             ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
                      FROM kline_daily WHERE symbol IN ({ph})
                    ) WHERE rn = 1""")
            prices = {r[0]: float(r[1]) for r in rows}
        except Exception:
            pass
    from app.services.trade_reversal import exclude_reversed
    today = _d.today().isoformat()
    items = []
    for m in listed:
        snap = accs[m.id].snapshot(prices)
        poss = snap.get("positions", []) or []


        all_trades = exclude_reversed(accs[m.id].state.get("trades", []) or [])
        items.append({
            "id": m.id, "name": m.name, "source": m.source,
            "initial_capital": m.initial_capital,
            "engine": "intraday_engine" if is_intraday_model(m) else (m.genome.params or {}).get("engine", ""),
            "total_asset": snap.get("total_asset", 0.0),
            "cash": snap.get("cash", 0.0),
            "market_value": snap.get("market_value", 0.0),
            "total_pnl": snap.get("total_pnl", 0.0),
            "total_pnl_pct": snap.get("total_pnl_pct", 0.0),
            "n_positions": len(poss),
            # 今日盈亏口径住在 equity_snapshot(唯一落点), 这里只负责把当前盯市总资产
            # 与"今日持仓是否全部取到价"喂进去 —— 缺价时它返回 None 而不是 0。
            **equity_snapshot.today_pnl(
                dd, f"model_{m.id}",
                total_asset=snap.get("total_asset", 0.0),
                all_priced=all(p.get("priced") for p in poss),
                today=today),
            "today_trades": sum(1 for t in all_trades if str(t.get("date", "")) == today),
            "n_trades_total": len(all_trades),
        })
    items.sort(key=lambda x: -x["total_pnl_pct"])
    return {"items": items, "count": len(items)}


@router.get("/evolve_runs")
def evolve_runs(request: Request, limit: int = Query(default=30, ge=1, le=100)):

    from app.services import evolution_runs as er
    return {"items": er.list_runs(request.app.state.repo.store.data_dir, limit)}


@router.get("/evolve_runs/{run_id}")
def evolve_run_detail(request: Request, run_id: str):

    from app.services import evolution_runs as er
    d = er.read_run(request.app.state.repo.store.data_dir, run_id)
    if not d:
        raise HTTPException(status_code=404, detail="run不存在")
    return d


@router.get("/{model_id}")
def get_model(request: Request, model_id: str):
    m = _store(request).get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    return m.to_json()


@router.post("/seed")
def seed(request: Request):
    """播种基座模型(幂等) + 后台自动回测评估(TaskManager: 可取消/状态可见)。"""
    from app.services.task_manager import TaskContext, task_manager
    store = _store(request)
    created = seed_models(store, request.app.state.strategy_engine)
    if created:
        svc = _backtest_service(request)
        ids = [m.id for m in created]

        def eval_seeds(ctx: TaskContext):
            from datetime import date as _d
            from datetime import timedelta as _td
            end = _d.today(); start = end - _td(days=365)
            done = 0
            for i, mid in enumerate(ids, 1):
                ctx.progress("seed_backtest", int(100 * (i - 1) / len(ids)),
                             f"基座回测 {i}/{len(ids)}")  # 含取消检查
                m = store.get(mid)
                if not m:
                    continue
                try:
                    evaluate_model(m, backtest_service=svc, start=start, end=end, n_trials=1)


                    if evaluation_failed(m):
                        logger.warning("seed回测失败 %s, 不写回(保留原指标): %s", mid, m.note)
                        continue
                    # 窄接口: 只合并本次算出的指标, 不拿陈旧对象整体覆盖 —— 一轮基座回测
                    # 跨度可达分钟级, 期间人工完全可能归档/上下架其中某个模型。
                    store.update_metrics(mid, m)
                    done += 1
                except Exception as _e:
                    logger.warning("seed回测失败 %s: %s", mid, _e)
            return {"backtested": done}
        _tid, reused = task_manager.submit("seed_backtest", eval_seeds)
        if reused:
            # 已有任务在跑 → 回测未启动(模型已播种, 指标待后续手动回测)。据实告知, 不假装。
            return {"created": [m.to_json() for m in created], "count": len(created),
                    "note": "基座已播种; 但服务器忙(已有后台任务), 回测评估未启动, 稍后可手动回测"}
        return {"created": [m.to_json() for m in created], "count": len(created),
                "note": "基座已播种，正在后台回测评估（1 年窗口）"}
    return {"created": [], "count": 0, "note": "没有新的公开示例模型可创建"}


@router.post("/{model_id}/backtest")
def backtest_model(
    request: Request,
    model_id: str,
    days: int = Query(default=_EVAL_DEFAULT_DAYS, ge=30, le=1500),
):
    """用真实回测引擎评估模型, 写回指标(sharpe/收益/回撤/胜率/DSR)。"""
    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    if not runs_daily_strategy(m):
        # 盘中/外部调仓模型不在 strategy_engine 注册表, 硬跑会抛 unknown strategy
        # (dsr_backfill_targets/listable_error 已同判据拦过, 这里补第三处漏判)。
        raise HTTPException(422, detail="该模型是盘中/外部调仓引擎驱动, 没有标准日线回测器可用")
    end = date.today()
    start = end - timedelta(days=days)
    svc = _backtest_service(request)
    evaluate_model(m, backtest_service=svc, start=start, end=end, n_trials=m.metrics.n_trials or 1)


    if evaluation_failed(m):
        raise HTTPException(status_code=422,
                            detail=f"回测失败, 未写回(保留原指标): {m.note}")


    merged = store.update_metrics(model_id, m)
    if merged is None:
        raise HTTPException(status_code=404, detail="模型在回测期间已被删除")
    return merged.to_json()


@router.post("/evolve")
def evolve(
    request: Request,
    days: int = Query(default=_EVAL_DEFAULT_DAYS, ge=60, le=1500),
    generations: int = Query(default=4, ge=1, le=12),
    population: int = Query(default=12, ge=6, le=30),
    keep_top: int = Query(default=3, ge=1, le=10),
    payload: dict = Body(default_factory=dict),
):
    """遗传搜索(TaskManager: 可取消): 立即返回 run_id, 进度/曲线看 /evolve_runs(图形化)。"""
    from app.services import evolution_runs as er
    from app.services.nn_resolver import private_model_callable
    private_model_callable("quant_evolution", "evolve")
    from app.services.quant_evolution import evolve as run_evolve
    from app.services.task_manager import TaskCancelled, TaskContext, task_manager

    store = _store(request)
    svc = _backtest_service(request)
    dd = request.app.state.repo.store.data_dir
    eng = request.app.state.strategy_engine
    end = date.today()
    start = end - timedelta(days=days)
    pool = payload.get("pool") if isinstance(payload.get("pool"), list) else None
    try:
        cap = max(30_000.0, float(payload.get("initial_capital") or 30_000.0))
    except (TypeError, ValueError):
        cap = 30_000.0
    run_id = er.create_run(dd, {"days": days, "generations": generations,
                                "population": population, "keep_top": keep_top,
                                "initial_capital": cap, "pool": pool})

    def run_evolve_task(ctx: TaskContext):
        # 详细进度/曲线仍走 evolution_runs(前端读它); TaskManager 管取消/串行/错误可见。
        def _prog(g):
            if ctx.cancelled():
                raise TaskCancelled()   # 每代检查, 协作式取消
            er.update_progress(dd, run_id, g)
        try:
            res = run_evolve(store=store, strategy_engine=eng, backtest_service=svc,
                             start=start, end=end, pool=pool, generations=generations,
                             population_size=population, keep_top=keep_top,
                             initial_capital=cap, progress_cb=_prog)
            er.finish_run(dd, run_id, res)
            return {"run_id": run_id}
        except TaskCancelled:
            er.finish_run(dd, run_id, None, error="用户取消")
            raise   # 交 submit 落 cancelled 终态
        except Exception as e:
            er.finish_run(dd, run_id, None, error=str(e)[:300])
            raise   # 交 submit 落 failed

    task_id, reused = task_manager.submit("evolve", run_evolve_task, idempotency_key="evolve")
    if reused:
        # 全局单活跃: 已有任务在跑 → evolve 未真正启动。**关掉刚建的 run 记录**(否则永久
        # running 幽灵), 返回 409 busy(此前忽略 reused → 假 started + 幽灵记录)。
        er.finish_run(dd, run_id, None, error="服务器忙(已有后台任务), 本次训练未启动, 请稍后再试")
        raise HTTPException(status_code=409,
                            detail="已有后台任务在运行(单worker串行), 请等它完成后再训练")
    return {"status": "started", "run_id": run_id, "job_id": task_id,
            "note": "训练已在后台开始, 进度看训练记录面板"}


@router.post("/{model_id}/status")
def set_status(request: Request, model_id: str, payload: dict = Body(default_factory=dict)):
    '设为 running(试运行) / active(启用) / archived(归档) / candidate'
    from app.services.paper_account import PaperAccount
    new_status = str(payload.get("status", "")).strip()
    if new_status not in {"running", "active", "archived", "candidate"}:
        raise HTTPException(status_code=400, detail="status 须为 running/active/archived/candidate")
    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    if new_status == "running":


        from app.services.quant_models import listable_error
        _err = listable_error(m)
        if _err:
            raise HTTPException(status_code=422, detail=_err)
    _prev_status = m.status
    m.status = new_status
    if new_status == "running":
        if _prev_status != "running":


            m.trial_started_at = date.today().isoformat()
        # 开始试运行: 初始化模型运行账户(资金规模=initial_capital), 立即参与自动交易
        PaperAccount(request.app.state.repo.store.data_dir,
                     initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    elif new_status in ("archived", "candidate"):
        m.listed = False   # 归档/退回候选 = 同时下架
    _save_or_409(store, m)
    return m.to_json()


@router.post("/{model_id}/list")
def set_listed(request: Request, model_id: str, payload: dict = Body(default_factory=dict)):
    """上架/下架模型。上架后用户端可见可跟踪, 平台每日运行其买卖(模型自有账户)。

    可同时设置资金规模 initial_capital(上架前调整, 运行账户按此初始化)。
    """
    from datetime import datetime

    from app.services.paper_account import PaperAccount

    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    listed = bool(payload.get("listed", True))
    cap = payload.get("initial_capital")
    if cap is not None:
        try:
            m.initial_capital = max(10_000.0, float(cap))
        except (TypeError, ValueError):
            pass
    if listed:


        from app.services.quant_models import listable_error
        _err = listable_error(m)
        if _err:
            raise HTTPException(status_code=422, detail=_err)
    m.listed = listed
    if listed:
        m.listed_at = datetime.now(UTC).isoformat(timespec="seconds")
        if m.status in ("candidate", "running"):
            m.status = "active"
        # 初始化模型运行账户(资金规模=initial_capital)
        PaperAccount(request.app.state.repo.store.data_dir,
                     initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    else:


        if m.status == "active":
            from app.services.quant_models import listable_error as _le
            _err = _le(m)
            m.status = "candidate" if _err else "running"
            if not _err:
                # active→running 是真转入(不是重复调用), 盖章试运行起点——同
                # set_status 的注释, 供 auto_promote_running 判满3交割日只认这
                # 之后的记录。
                m.trial_started_at = date.today().isoformat()
    _save_or_409(store, m)
    return m.to_json()


@router.post("/{model_id}/duplicate")
def duplicate(request: Request, model_id: str, payload: dict = Body(default_factory=dict)):
    from app.api.model_duplicate import duplicate_response
    return duplicate_response(_store(request), model_id, payload)


def _fill_stock_names(repo, items: list[dict]) -> None:
    """交割单/动作记录的股票名从 instruments 解析并**强制覆盖**——历史记录里有空名
    (record_action 曾存空)也有假名(盘中信号曾把新闻标题存进 name), 都以维表真名为准。"""
    from app.services.stock_names import heal_names
    heal_names(repo, items)


@router.get("/{model_id}/actions")
def model_actions(request: Request, model_id: str, limit: int = Query(default=50, ge=1, le=500)):
    """模型运行的买卖动作记录(最新在前)。"""
    from app.services.model_runner import recent_actions
    repo = request.app.state.repo
    items = recent_actions(repo.store.data_dir, model_id, limit)


    try:
        from app.services.paper_account import PaperAccount
        from app.services.trade_reversal import excluded_trade_ids
        _m = _store(request).get(model_id)
        if _m:
            _acc = PaperAccount(repo.store.data_dir, initial_cash=_m.initial_capital,
                                 account_id=f"model_{model_id}")
            _excluded = excluded_trade_ids(_acc.state.get("trades", []) or [])
            if _excluded:
                items = [a for a in items if str(a.get("action_id") or "") not in _excluded]
    except Exception:
        logger.warning("成交流水排除冲正配对失败(不阻断展示, 按未排除处理)", exc_info=True)
    _fill_stock_names(repo, items)   # 交割单补股票名(item5)
    return {"items": items}


@router.get("/{model_id}/account")
def model_account(request: Request, model_id: str):
    """模型运行账户快照(持仓/现金/盈亏/近期交割)——完整拟真模拟交易的交割单。"""
    from app.api.compat import _last_prices
    from app.services.paper_account import PaperAccount

    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    acc = PaperAccount(request.app.state.repo.store.data_dir,
                       initial_cash=m.initial_capital, account_id=f"model_{model_id}")
    acc.settle_t1()
    codes = list(acc.state.get("positions", {}).keys())
    snap = acc.snapshot(_last_prices(request, codes))
    # 持仓/交割的假股票名(历史新闻标题污染)强制用维表真名覆盖
    from app.services.stock_names import heal_names
    heal_names(request.app.state.repo, snap.get("positions", []))
    heal_names(request.app.state.repo, snap.get("recent_trades", []))
    snap["initial_capital"] = m.initial_capital
    snap["listed"] = m.listed
    return snap


@router.get("/{model_id}/closed_positions")
def model_closed_positions(request: Request, model_id: str):
    '该模型的**已清仓**记录(一次完整的建仓→归零), 后台「模型交易」下钻用'
    from app.services.paper_account import PaperAccount
    from app.services.position_lifecycle import build_closed_positions
    from app.services.stock_names import heal_names

    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    dd = request.app.state.repo.store.data_dir
    acc = PaperAccount(dd, initial_cash=m.initial_capital, account_id=f"model_{model_id}")
    # 账本是时间正序的, build_closed_positions 就要正序, 不用 reversed
    raw = list(acc.state.get("trades", []) or [])
    heal_names(request.app.state.repo, raw)
    closed = build_closed_positions(raw, dd)
    heal_names(request.app.state.repo, closed)
    return {"model_id": model_id, "items": closed, "total": len(closed)}


@router.post("/{model_id}/reflect")
def model_reflect(request: Request, model_id: str):
    """对模型交割做复盘, 生成教训(队列#11)。"""
    from app.services.model_reflection import reflect
    store = _store(request)
    m = store.get(model_id)
    return reflect(request.app.state.repo.store.data_dir, model_id, m.name if m else "")


@router.get("/{model_id}/reflections")
def model_reflections(request: Request, model_id: str):
    """模型历史复盘记录。"""
    from app.services.model_reflection import read_reflections
    return {"items": read_reflections(request.app.state.repo.store.data_dir, model_id)}


@router.get("/{model_id}/detail")
def model_detail(request: Request, model_id: str):
    """模型详情(需求⑦): 基因参数 + 进化谱系(基座/迭代/参数) + 回测净值曲线 +
    运行收益曲线(由交割动作推算) + 交割单。"""
    from app.api.compat import _last_prices
    from app.services.model_runner import recent_actions
    from app.services.paper_account import PaperAccount

    store = _store(request)
    m = store.get(model_id)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    dd = request.app.state.repo.store.data_dir

    # 运行账户 + 交割单
    acc = PaperAccount(dd, initial_cash=m.initial_capital, account_id=f"model_{model_id}")
    acc.settle_t1()
    codes = list(acc.state.get("positions", {}).keys())
    snap = acc.snapshot(_last_prices(request, codes))
    actions = recent_actions(dd, model_id, 200)


    from app.services.trade_reversal import excluded_trade_ids
    _acc_trades = acc.state.get("trades", [])
    _excluded = excluded_trade_ids(_acc_trades)
    run_curve = []
    by_day: dict[str, float] = {}
    for t in _acc_trades:
        if str(t.get("source_action_id") or "") in _excluded:
            continue
        d = str(t.get("date", ""))[:10]
        if not d:
            continue
        by_day.setdefault(d, 0.0)
        if str(t.get("side", "")).upper() == "SELL":
            by_day[d] += float(t.get("realized_pnl") or 0)


    if not by_day:
        for a in actions:
            d = str(a.get("date", ""))[:10]
            if d:
                by_day.setdefault(d, 0.0)
    cum = m.initial_capital
    for d in sorted(by_day):
        cum += by_day[d]
        run_curve.append({"date": d, "equity": round(cum, 2)})

    j = m.to_json()
    j["backtest_curve"] = m.backtest_curve
    j["lineage"] = m.lineage
    j["run_curve"] = run_curve
    j["account"] = {"total_asset": snap.get("total_asset", 0), "cash": snap.get("cash", 0),
                    "positions": snap.get("positions", []), "total_pnl": snap.get("total_pnl", 0),
                    "total_pnl_pct": snap.get("total_pnl_pct", 0)}


    j["actions"] = [a for a in actions if str(a.get("action_id") or "") not in _excluded]
    return j


def _import_one(store: ModelStore, pkg: dict) -> QuantModel | None:
    '把一个旧平台模型包(qt_model_package)转为新平台 QuantModel'
    from app.services.quant_models import Genome, ModelMetrics, QuantModel, new_model_id

    m = pkg.get("model") if isinstance(pkg.get("model"), dict) else pkg
    if not isinstance(m, dict) or not m.get("name"):
        return None
    key = str(m.get("model_key") or "")
    # 幂等: 同 model_key 已导入过则跳过
    for existing in store.list():
        if existing.note.startswith(f"[旧平台导入 {key}]"):
            return None
    p = m.get("default_parameters") or {}
    bt = m.get("backtest") or {}
    hold = int(float(p.get("paper_max_hold_days") or p.get("max_hold_days") or 5))
    maxpos = max(1, round(float(p.get("max_positions") or 5)))
    stop = p.get("stop_loss_pct")
    stop_loss = round(float(stop) / 100, 4) if stop is not None else None
    cap = float(p.get("account_initial_cash") or 1_000_000.0)
    model = QuantModel(
        id=new_model_id(),
        name=f"{m.get('name')}({key[-6:] if key else '旧'})",
        source="evolution" if (m.get("model_type") == "genetic_evolution") else "manual",
        genome=Genome(
            strategy_id=str(p.get("strategy_id") or "legacy_external"),
            params={k: v for k, v in p.items()},
            holding_days=max(1, min(30, hold)),
            max_positions=max(1, min(10, maxpos)),
            stop_loss=stop_loss,
        ),
        metrics=ModelMetrics(
            sharpe=float(bt.get("sharpe") or 0.0),
            total_return=float(bt.get("return_pct") or 0.0) / 100,
            max_drawdown=float(bt.get("max_drawdown_pct") or 0.0) / 100,
            win_rate=float(bt.get("win_rate") or 0.0) / 100,
            n_trades=int(bt.get("trade_count") or 0),
        ),
        window={"start": str(bt.get("start") or ""), "end": str(bt.get("end") or "")},
        initial_capital=cap,
        status="candidate",
        note=f"[旧平台导入 {key}] 指标为旧平台真实回测({bt.get('start','')}~{bt.get('end','')}); "
             f"新闻/AI打分基因已存参数, 在新平台运行前请重新回测评估。",
    )
    store.save(model)
    return model


@router.post("/import")
def import_models(request: Request, payload: dict = Body(default_factory=dict)):
    '导入模型'
    store = _store(request)
    dd = request.app.state.repo.store.data_dir
    raw = payload.get("models")
    # —— 原生备份格式 ——
    if isinstance(raw, list) and raw and isinstance(raw[0], dict) and "genome" in raw[0]:
        from app.services import model_artifacts as _ma
        from app.services.quant_models import QuantModel

        overwrite = bool(payload.get("overwrite"))
        # 产物**先全验后落盘**(与 remote import_native 同一口径): 校验不过就整批拒,
        # 免得模型进去了权重没进去, 又攒出一批空壳。
        art_plan = _ma.plan_restore(dd, payload.get("artifacts") or {})
        if art_plan["errors"]:
            raise HTTPException(status_code=400, detail={
                "status": "rejected", "artifact_errors": art_plan["errors"],
                "note": "产物校验未通过, **未写入任何文件**(模型与权重都没动)"})
        art_res = _ma.apply_restore(art_plan)
        existing = {m.id for m in store.list()}
        imported, skipped, failed, incomplete = [], 0, 0, {}
        demoted: dict[str, str] = {}   # 因上架闸降级为不可交易的模型(见 demote_if_not_listable)
        for j in raw:
            mid = str(j.get("id") or "")
            if mid and mid in existing and not overwrite:
                skipped += 1
                continue
            try:
                m = QuantModel.from_json(j)
                _ma.attach_digests(m, art_res["digests"])
                from app.services.quant_models import demote_if_not_listable
                _demoted_reason = demote_if_not_listable(m)
                if _demoted_reason:
                    demoted[m.id] = _demoted_reason
                store.save(m)
                imported.append(m.name)
                miss = [a["name"] for a in _ma.describe(dd, m) if not a["found"]]
                if miss:            # 不静默: 存进去了但跑不起来, 必须让调用方看见
                    incomplete[m.id] = miss
                    logger.error("模型 %s 缺外部产物 %s —— 已保存但**无法运行**", m.id, miss)
            except Exception as e:      # 单条坏数据不该中断整批恢复
                failed += 1
                logger.warning("模型导入失败(id=%s): %s", j.get("id"), str(e)[:120])
        logger.info("模型导入(原生备份): 成功%d 跳过%d 失败%d overwrite=%s 产物%s",
                    len(imported), skipped, failed, overwrite, art_res["digests"])
        if demoted:
            logger.warning("模型导入: %d 个模型因上架闸被降级为不可交易 %s",
                           len(demoted), list(demoted)[:10])
        return {"status": "ok", "format": "native_backup", "imported": len(imported),
                "skipped": skipped, "failed": failed, "items": imported[:20],
                "artifacts": art_res, "incomplete_models": incomplete,
                "demoted_models": demoted,
                "note": ("" if not (incomplete or demoted) else
                         ("⚠️ 上列模型缺权重, 已保存但**无法运行** —— "
                          "导出时请带 include_artifacts=true 重新备份"
                          if incomplete else "") +
                         ("" if not demoted else
                          f" ⚠️ {len(demoted)} 个模型带 live 不支持的执行参数, "
                          "已保存但**降级为不可交易**(不会自动下单), 详见 demoted_models"))}

    # —— 旧平台包格式 ——
    items = payload.get("items") if payload.get("kind") == "qt_model_package_batch" else [payload]
    created = []
    for pkg in items or []:
        m = _import_one(store, pkg)
        if m:
            created.append(m.to_json())
    return {"status": "ok", "format": "legacy_package", "imported": len(created),
            "items": [m["name"] for m in created[:20]]}


@router.post("/cleanup")
def cleanup_models(request: Request):
    """清理无效模型: 未上架且(0交易且0夏普)的空模型(用户报: 库里有数据=0的模型)。"""
    store = _store(request)
    removed = []
    for m in store.list():
        if not m.listed and m.metrics.n_trades == 0 and abs(m.metrics.sharpe) < 1e-6            and m.metrics.total_return == 0:
            store.delete(m.id)
            removed.append(m.name)
    return {"status": "ok", "removed": len(removed), "names": removed[:30]}


@router.post("/import_legacy")
def import_legacy(request: Request):
    '一键导入内置的旧平台模型包(data_seed/legacy_models.json)'
    import json as _json
    from pathlib import Path as _P

    seed = _P(__file__).resolve().parent.parent / "data_seed" / "legacy_models.json"
    if not seed.exists():
        raise HTTPException(status_code=404, detail="内置旧模型包不存在")
    data = _json.loads(seed.read_text(encoding="utf-8"))
    store = _store(request)
    created = []
    for pkg in data.get("items", []):
        m = _import_one(store, pkg)
        if m:
            created.append(m.name)
    return {"status": "ok", "imported": len(created), "total_in_seed": data.get("count", 0)}


@router.post("/run_daily")
def run_daily(request: Request):
    """手动触发所有上架模型跑一日运作(盘后调度器每交易日也会自动跑)。取价失败时返回体带 aborted。"""
    from app.services.model_runner import run_all_listed
    from app.services.price_lookup import last_close_prices_strict

    store = _store(request)
    result = run_all_listed(
        data_dir=request.app.state.repo.store.data_dir,
        store=store,
        strategy_engine=request.app.state.strategy_engine,
        last_prices_fn=lambda codes: last_close_prices_strict(request.app.state.repo, codes),
        depth_service=getattr(request.app.state, "depth_service", None),
    )
    return result


@router.delete("/{model_id}")
def delete_model(request: Request, model_id: str):
    ok = _store(request).delete(model_id)
    if not ok:
        raise HTTPException(status_code=404, detail="模型不存在")
    return {"status": "ok", "deleted": model_id}
