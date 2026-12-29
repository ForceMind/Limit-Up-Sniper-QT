'run 批次(P4-1 增量 B 第五批): 6 个模型运行/回测任务, 原样搬自 `_run_task_body`'
from __future__ import annotations

import logging

from fastapi import HTTPException

from app.api.remote.common import _submit_remote
from app.api.remote.tasks import Ctx, register

logger = logging.getLogger(__name__)


@register("evolve")
def evolve(c: Ctx) -> dict:
    from datetime import date, timedelta

    from app.backtest.engine import BacktestEngine
    from app.backtest.strategy import StrategyBacktestService
    from app.services.nn_resolver import private_model_callable
    private_model_callable("quant_evolution", "evolve")
    from app.services.quant_evolution import evolve as run_evolve
    svc = StrategyBacktestService(BacktestEngine(c.request.app.state.repo), c.eng)
    days = int(c.q("days", 365)); gens = int(c.q("generations", 4))
    pop = int(c.q("population", 12)); keep = int(c.q("keep_top", 3))
    cap = float(c.q("initial_capital", 30000))
    end = date.today(); start = end - timedelta(days=days)
    res = run_evolve(store=c.store, strategy_engine=c.eng, backtest_service=svc,
                     start=start, end=end, pool=None, generations=gens,
                     population_size=pop, keep_top=keep, initial_capital=cap)
    return {"task": c.task, "summary": res.get("summary", {}),
            "created": [m.get("name") for m in res.get("created", [])]}


@register("run_daily")
def run_daily(c: Ctx) -> dict:
    from app.services.model_runner import run_all_listed
    from app.services.price_lookup import last_close_prices_strict
    # 严格取价: 查询失败时整轮中止, 返回体带 aborted(不再按"没有价格"静默漏卖)
    res = run_all_listed(data_dir=c.dd, store=c.store, strategy_engine=c.eng,
                         last_prices_fn=lambda codes: last_close_prices_strict(c.request.app.state.repo, codes),
                         depth_service=getattr(c.request.app.state, "depth_service", None))
    return {"task": c.task, **res}


@register("backtest")
def backtest(c: Ctx) -> dict:
    from datetime import date, timedelta

    from app.backtest.engine import BacktestEngine
    from app.backtest.strategy import StrategyBacktestService
    from app.services.quant_models import evaluate_model, evaluation_failed
    mid = str(c.q("model_id", ""))
    m = c.store.get(mid)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    svc = StrategyBacktestService(BacktestEngine(c.request.app.state.repo), c.eng)
    days = int(c.q("days", 365)); end = date.today()
    evaluate_model(m, backtest_service=svc, start=end - timedelta(days=days),
                   end=end, n_trials=m.metrics.n_trials or 1)


    if evaluation_failed(m):
        raise HTTPException(status_code=422,
                            detail=f"回测失败, 未写回(保留原指标): {m.note}")
    # 窄接口: 与 /api/models/{id}/backtest 同形状(同步端点里跑完整回测, 跨度秒~分钟),
    # 只合并本次算出的指标, 不拿陈旧对象把期间的归档/上下架回滚掉。
    merged = c.store.update_metrics(mid, m)
    if merged is None:
        raise HTTPException(status_code=404, detail="模型在回测期间已被删除")
    return {"task": c.task, "model_id": mid, "sharpe": merged.metrics.sharpe,
            "total_return": merged.metrics.total_return,
            "n_trades": merged.metrics.n_trades}


@register("backtest_zero")
def backtest_zero(c: Ctx) -> dict:
    # 批量补回测零数据模型(逐个evaluate; 建议先跑 sync_floats)
    def _bt_fn(ctx):
        # 限流版: 连续全量回测曾把3.6G小内存宿主打爆(OOM连宿主一起失联)。
        # 每批10个 + 每个回测后强制GC + 间隔5s + 内存水位检查(超85%停止)。
        # ctx.progress 使其可在后台取消(逐个检查)。
        import gc
        import time as _time
        from datetime import date as _dt2
        from datetime import timedelta as _td2

        from app.backtest.engine import BacktestEngine
        from app.backtest.strategy import StrategyBacktestService
        from app.services.quant_models import evaluate_model, evaluation_failed
        svc = StrategyBacktestService(BacktestEngine(c.request.app.state.repo), c.eng)
        end = _dt2.today()
        targets = [m for m in c.store.list() if not m.metrics.n_trades][:10]
        logger.info("backtest_zero: 本批 %d 个零数据模型开始补回测(限流版)…", len(targets))
        ok = 0
        for i, m in enumerate(targets, 1):
            ctx.progress("backtest", int(100 * (i - 1) / max(1, len(targets))),
                         f"补回测 {i}/{len(targets)} {m.name[:16]}")  # 含取消检查
            try:
                import psutil  # type: ignore[import-untyped]
                if psutil.virtual_memory().percent > 85:
                    logger.warning("backtest_zero: 内存 >85%%, 提前停止(已跑 %d)", i - 1)
                    break
            except ImportError:
                pass
            try:
                evaluate_model(m, backtest_service=svc, start=end - _td2(days=365),
                               end=end, n_trials=m.metrics.n_trials or 1)


                if evaluation_failed(m):
                    logger.warning("backtest_zero: %s 回测失败, 不写回(保留原指标): %s",
                                   m.id, m.note)
                    gc.collect()
                    _time.sleep(5)
                    continue


                merged = c.store.update_metrics(m.id, m)
                if merged is None:
                    # 不 continue: 循环末尾的 gc + 5s 间隔是限流(曾把 3.6G 宿主打爆),
                    # 不能因为一个模型没写回就跳过。
                    logger.warning("backtest_zero: 模型 %s 回测期间已被删除, 未写回", m.id)
                elif merged.metrics.n_trades:
                    ok += 1
                logger.info("backtest_zero: %d/%d %s → %d笔", i, len(targets),
                            m.name[:20], m.metrics.n_trades)
            except Exception as e:
                logger.warning("backtest_zero %s 失败: %s", m.id, e)
            gc.collect()
            _time.sleep(5)
        logger.info("backtest_zero: 本批完成 %d/%d 有数据(还有剩余可再触发)", ok, len(targets))
        return {"backtested": ok, "batch": len(targets)}
    return _submit_remote(c.task, "backtest_zero", _bt_fn,
                          "零数据模型补回测(限流: 每批10个+GC+间隔), 可取消, 进度见系统日志")


@register("submit_target_portfolio")
def submit_target_portfolio(c: Ctx) -> dict:

    from datetime import date as _date

    mid = str(c.q("model_id", ""))
    m = c.store.get(mid)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    from app.services.quant_models import is_external_rebalance_model, is_model_trading
    if not is_external_rebalance_model(m):
        raise HTTPException(status_code=400, detail="非 external_rebalance 模型, 拒绝调仓")


    if not is_model_trading(m):
        _sd = f"(开始交易日 {m.start_date})" if m.start_date else ""
        raise HTTPException(status_code=409,
                            detail=f"模型未处于交易态或尚未到开始交易日{_sd}, 拒绝调仓")
    targets = c.body.get("targets") or []
    if not isinstance(targets, list) or len(targets) > 60:
        raise HTTPException(status_code=400, detail="targets 非法(需列表且≤60)")


    if not all(isinstance(t, dict) for t in targets):
        raise HTTPException(status_code=400, detail="targets 元素非法(需是对象, 如 {\"code\": \"600000\"})")


    bad = [i for i, t in enumerate(targets) if not str(t.get("code", "")).strip()]
    if bad:
        raise HTTPException(status_code=400,
                            detail=f"targets 第{bad[:5]}个元素缺少合法 code(共{len(bad)}个)")
    codes = [str(t.get("code", "")).strip() for t in targets]
    as_of = str(c.q("as_of", "")) or _date.today().isoformat()
    # 非法 as_of 尽早拒绝(400), 不要等到落进 PaperAccount 才在每笔买卖上默默 rejected
    # ——那样调用方拿到的是一个"全部 skips"的 200, 看不出真正原因。PaperAccount.buy/
    # sell 内部仍有同一份校验(normalize_as_of, 唯一真正的强制点), 这里只是提前报错。
    try:
        _as_of_parsed = _date.fromisoformat(as_of)
    except ValueError as e:
        raise HTTPException(status_code=400,
                            detail=f"as_of 非法(需 ISO 日期 YYYY-MM-DD): {as_of!r}") from e
    if _as_of_parsed.isoformat() != as_of:
        raise HTTPException(status_code=400,
                            detail=f"as_of 非法(需 ISO 日期 YYYY-MM-DD): {as_of!r}")


    if _as_of_parsed > _date.today():
        raise HTTPException(status_code=400,
                            detail=f"as_of 不得晚于今天: {as_of}(未来日期会把持仓永久冻结)")
    _allow_hist = str(c.q("allow_history", "")).strip().lower() == "true"
    if _as_of_parsed < _date.today() and not _allow_hist:
        raise HTTPException(
            status_code=400,
            detail=f"as_of={as_of} 是历史日期: 补投历史调仓请显式传 allow_history=true"
                   "(历史买入会绕过 T+1 冻结, 必须是有意为之)")


    from app.services.rebalance_coordinator import decide_exposure, execute, fetch_prices


    prices, untradable, prev_closes = fetch_prices(c.dd, [m], codes)
    exposure, trend = decide_exposure(c.request.app.state.repo, c.dd)
    try:
        res = execute(c.dd, m, targets, prices, as_of, exposure, untradable=untradable,
                      depth_service=getattr(c.request.app.state, "depth_service", None),
                      prev_closes=prev_closes, allow_history=_allow_hist)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info("组合调仓(%s): 仓位%.0f%%(%s) %s", m.name, exposure * 100,
                trend.get("source", "已配置模型"), res)
    return {"task": c.task, "model_id": mid, "as_of": as_of,
            "exposure": exposure, "trend": trend, "untradable": sorted(untradable), **res}


@register("model_runtime")
def model_runtime(c: Ctx) -> dict:


    from app.api.compat import _last_prices
    from app.services import model_runtime_view
    mid = str(c.q("model_id", "") or "").strip()

    def _cap(name, default, lo, hi):
        try:
            return max(lo, min(hi, int(c.q(name, default))))
        except (TypeError, ValueError):
            return default

    if mid:
        m = c.store.get(mid)
        if not m:
            raise HTTPException(status_code=404, detail="模型不存在")
        models = [m]
    else:
        models = c.store.list()
        if str(c.q("listed_only", "")).lower() in ("1", "true", "yes"):
            models = [m for m in models if m.listed]
    return {"task": c.task, **model_runtime_view.build(
        c.dd, models,
        # 行情库只作为**通道**传进去: 市场基准(全市场等权同期收益)与两道总闸状态
        # 都在服务内部取, 合并成一趟查询 —— 与"最新价批量取一次"同一条纪律。
        repo=c.request.app.state.repo,
        last_prices_fn=lambda codes: _last_prices(c.request, codes),
        equity_points=_cap("equity_points", 60, 0, 2000),
        decisions=_cap("decisions", 20, 0, 500),
        # 明细(逐点曲线+决策原文)只在查单个模型时给 —— 全量 100 模型带明细约 2MB,
        # 一次拿回来会超时。返回体的 detail/omitted 会把这个取舍说清楚。
        detail=bool(mid))}
