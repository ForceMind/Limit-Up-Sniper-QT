'models 批次(P4-1 增量 B 第四批): 15 个模型库任务, 原样搬自 `_run_task_body`'
from __future__ import annotations

import logging
from datetime import UTC

from fastapi import HTTPException

from app.api.remote.common import _submit_remote
from app.api.remote.tasks import Ctx, register

logger = logging.getLogger(__name__)


@register("import_legacy")
def import_legacy(c: Ctx) -> dict:
    import json as jj
    from pathlib import Path as P

    from app.api.models import _import_one
    seed = P(__file__).resolve().parent.parent / "data_seed" / "legacy_models.json"
    data = jj.loads(seed.read_text(encoding="utf-8")) if seed.exists() else {"items": []}
    n = sum(1 for pkg in data.get("items", []) if _import_one(c.store, pkg))
    return {"task": c.task, "imported": n, "total_in_seed": data.get("count", 0)}


@register("list_models")
def list_models(c: Ctx) -> dict:
    st = c.q("status", "") or None
    models = c.store.list(status=st)
    try:
        lim = int(c.q("limit", 100))
    except (TypeError, ValueError):
        lim = 100
    zero_only = str(c.q("zero_only", "")).lower() in ("1", "true", "yes")
    if zero_only:
        models = [m for m in models if not m.metrics.n_trades]
    return {"task": c.task, "count": len(models),
            "items": [{"id": m.id, "name": m.name, "source": m.source,
                       "listed": m.listed, "status": m.status, "sharpe": m.metrics.sharpe,
                       "initial_capital": m.initial_capital,
                       "strategy_id": m.genome.strategy_id,
                       "n_trials": m.metrics.n_trials,
                       "n_trades": m.metrics.n_trades,

                       "created_at": m.created_at, "updated_at": m.updated_at,
                       "listed_at": m.listed_at,
                       "data_end": (m.window or {}).get("end", ""),
                       "data_start": (m.window or {}).get("start", "")}
                      for m in models[:lim]]}


@register("export_model")
def export_model(c: Ctx) -> dict:
    # 导出单模型完整 JSON(genome+params), 供本地重训/重回测后再 import_native 推回。
    mid = str(c.q("model_id", ""))
    m = c.store.get(mid)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")


    from app.services import model_artifacts as _ma
    want_content = str(c.q("include_artifacts", "")).lower() in ("1", "true", "yes")
    arts = _ma.collect(c.dd, [m], include_content=want_content)
    return {"task": c.task, "model": m.to_json(), "artifacts": arts,
            "artifacts_complete": all(a.get("found") for a in arts.values()),
            "artifacts_embedded": want_content}


@register("backfill_curve_metrics")
def backfill_curve_metrics(c: Ctx) -> dict:


    from app.services.quant_models import returns_from_curve, sharpe_maxdd_from_curve
    fixed = []
    for m in c.store.list():
        curve = getattr(m, "backtest_curve", None)
        if not curve:
            continue
        need_risk = m.metrics.sharpe == 0.0 or m.metrics.max_drawdown == 0.0
        need_ret = m.metrics.annual_return == 0.0 or m.metrics.total_return == 0.0
        if not (need_risk or need_ret):
            continue
        changed = False
        if need_risk:
            s, dd = sharpe_maxdd_from_curve(curve)
            if m.metrics.sharpe == 0.0 and s:
                m.metrics.sharpe = s
                changed = True
            if m.metrics.max_drawdown == 0.0 and dd:
                m.metrics.max_drawdown = dd
                changed = True
        if need_ret:
            tot, ann = returns_from_curve(curve)
            if m.metrics.total_return == 0.0 and tot:
                m.metrics.total_return = tot
                changed = True
            if m.metrics.annual_return == 0.0 and ann:
                m.metrics.annual_return = ann
                changed = True
        if changed:
            c.store.save(m)
            fixed.append({"id": m.id, "name": m.name,
                          "sharpe": m.metrics.sharpe,
                          "max_drawdown": m.metrics.max_drawdown,
                          "annual_return": m.metrics.annual_return,
                          "total_return": m.metrics.total_return})
    return {"task": c.task, "fixed_count": len(fixed), "fixed": fixed}


@register("set_listed")
def set_listed(c: Ctx) -> dict:
    from datetime import datetime

    from app.services.paper_account import PaperAccount
    mid = str(c.q("model_id", ""))
    m = c.store.get(mid)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    listed = bool(c.q("listed", True))
    cap = c.q("initial_capital", None)
    if cap is not None:
        try:
            m.initial_capital = max(10000.0, float(cap))
        except (TypeError, ValueError):
            pass
    if listed:
        # 上架闸: 与 api/models.py 同一真源(quant_models.listable_error), 见那里的说明
        from app.services.quant_models import listable_error
        _err = listable_error(m)
        if _err:
            raise HTTPException(status_code=422, detail=_err)
    m.listed = listed
    if listed:
        m.listed_at = datetime.now(UTC).isoformat(timespec="seconds")


        if m.status in ("candidate", "running", "archived"):
            m.status = "active"
        PaperAccount(c.dd, initial_cash=m.initial_capital, account_id=f"model_{m.id}")
    elif m.status == "active":


        from app.services.quant_models import listable_error as _le
        _err = _le(m)
        m.status = "candidate" if _err else "running"
        if not _err:


            from datetime import date as _date
            m.trial_started_at = _date.today().isoformat()
    c.store.save(m)
    return {"task": c.task, "model_id": mid, "listed": m.listed,
            "initial_capital": m.initial_capital}


@register("restart_trial")
def restart_trial(c: Ctx) -> dict:
    '把模型重新拉回全新一轮试运行(listed=False, status=running, 试运行起点=今天)'
    mid = str(c.q("model_id", ""))
    m = c.store.get(mid)
    if not m:
        raise HTTPException(status_code=404, detail="模型不存在")
    # 上架闸: 与其它"置模型为交易态"入口同一真源(quant_models.listable_error),
    # 见 test_no_unknown_trading_state_writer 的说明——直接写 status="running"
    # 必须先过这道闸, 不能绕开。
    from app.services.quant_models import listable_error
    _err = listable_error(m)
    if _err:
        raise HTTPException(status_code=422, detail=_err)
    from datetime import date as _date
    m.listed = False
    m.status = "running"
    m.trial_started_at = _date.today().isoformat()
    c.store.save(m)
    return {"task": c.task, "model_id": mid, "status": m.status,
            "listed": m.listed, "trial_started_at": m.trial_started_at}


@register("duplicate_model")
def duplicate_model(c: Ctx) -> dict:

    from app.services.model_duplicate import DuplicateError, duplicate_many
    mid = str(c.q("model_id", "") or "").strip()
    dates = c.q("start_dates", None)
    if isinstance(dates, str):
        dates = [s.strip() for s in dates.split(",") if s.strip()]
    try:
        kids = duplicate_many(c.store, mid, dates, name_prefix=c.q("name", None))
    except DuplicateError as e:
        raise HTTPException(status_code=e.http_status, detail=e.detail()) from None
    return {"task": c.task, "model_id": mid, "created": len(kids),
            "copies": [{"id": k.id, "name": k.name, "start_date": k.start_date,
                        "status": k.status} for k in kids]}


@register("set_model_params")
def set_model_params(c: Ctx) -> dict:
    # 组合参数调整(如 NN 缓冲带 in_rank/out_rank)。走专用通路而非 export→改→import_native:
    # 后者要重建整个模型对象, 有丢曲线/谱系/运行状态的风险。校验/审计在 service 层。
    from app.services.model_params import ParamUpdateError, update_model_params
    mid = str(c.q("model_id", ""))
    try:
        res = update_model_params(c.store, mid, c.body.get("params") or {})
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ParamUpdateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"task": c.task, "model_id": mid, **res}


@register("recompute_intraday_sharpe")
def recompute_intraday_sharpe(c: Ctx) -> dict:
    # 用修正后的年化因子(按曲线真实点频, 不再硬编码√252)重算**盘中模型**夏普/回撤。
    # **默认 dry_run**: 先看清要改哪些、改成什么, 确认后再传 dry_run=false 落库。
    from app.services.model_metadata import recompute_intraday_sharpe
    dry = str(c.q("dry_run", "true")).strip().lower() not in ("0", "false", "no")
    return {"task": c.task, **recompute_intraday_sharpe(c.store, dry_run=dry)}


@register("set_backtest_curve")
@register("set_display_text")
def set_metadata(c: Ctx) -> dict:
    # 展示元数据维护(非交易行为), 与 set_model_params 分开走 —— 见
    # services/model_metadata.py: 曲线是单一真源, 指标一律由曲线推导, 传指标报错。
    from app.services.model_metadata import (
        MetadataUpdateError,
        apply_backtest_curve,
        update_display_text,
    )
    mid = str(c.q("model_id", ""))
    try:
        if c.task == "set_backtest_curve":
            res = apply_backtest_curve(c.store, mid, c.body.get("curve"),
                                       note=c.body.get("note"))
        else:
            res = update_display_text(c.store, mid, c.body.get("fields") or {})
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except MetadataUpdateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"task": c.task, "model_id": mid, **res}


@register("export_all_models")
def export_all_models(c: Ctx) -> dict:


    from app.services import model_artifacts as _ma
    _models = c.store.list()
    want_content = str(c.q("include_artifacts", "")).lower() in ("1", "true", "yes")
    return {"task": c.task, "count": len(_models),
            "models": [m.to_json() for m in _models],
            "artifacts": _ma.collect(c.dd, _models, include_content=want_content),
            "artifacts_embedded": want_content,
            **_ma.completeness(c.dd, _models),
            "note": ("" if want_content else
                     "未内嵌权重内容: 此备份可查阅/作重训参考, **不足以恢复NN模型**。"
                     "要可恢复的备份请带 include_artifacts=true。")}


@register("archive_models")
def archive_models(c: Ctx) -> dict:
    # 批量归档(模型库大扫除): c.body.keep_ids 之外全部 archived+下架。
    # 只归档不删, 数据保留; 需要时后台可重新「开始运行」。
    keep = set(c.body.get("keep_ids") or [])
    if not keep:
        raise HTTPException(status_code=400, detail="必须显式提供 keep_ids(防误清空)")
    archived = []
    for m in c.store.list():
        if m.id in keep or m.status == "archived":
            continue
        m.status = "archived"
        m.listed = False
        c.store.save(m)
        archived.append(m.id)
    return {"task": c.task, "archived": len(archived), "kept": sorted(keep)}


@register("purge_archived_models")
def purge_archived_models(c: Ctx) -> dict:


    from collections import Counter as _Counter
    dry = str(c.body.get("dry_run", c.q("dry_run", "true"))).lower() not in ("0", "false", "no")
    only_sid = str(c.q("strategy_id", "")).strip()   # 可选: 只删某个策略的(如 low_turnover_boards)
    targets = [m for m in c.store.list()
               if m.status == "archived" and not m.listed
               and (not only_sid or m.genome.strategy_id == only_sid)]
    by_sid = dict(_Counter(m.genome.strategy_id for m in targets))
    listing = [{"id": m.id, "name": m.name, "strategy_id": m.genome.strategy_id,
                "created_at": m.created_at} for m in targets]
    if dry:
        return {"task": c.task, "dry_run": True, "would_delete": len(targets),
                "by_strategy": by_sid, "models": listing,
                "note": "这是预演, 一个字节都没删。确认清单无误后传 dry_run=false 真删。"}
    deleted, failed = [], []
    for m in targets:
        (deleted if c.store.delete(m.id) else failed).append(m.id)
    logger.warning("永久删除归档模型 %d 个(失败 %d): %s",
                   len(deleted), len(failed), ",".join(deleted[:20]))
    return {"task": c.task, "dry_run": False, "deleted": len(deleted),
            "failed": len(failed), "failed_ids": failed, "by_strategy": by_sid}


@register("import_native")
def import_native(c: Ctx) -> dict:

    from app.services import model_artifacts as _ma
    from app.services.quant_models import QuantModel
    items = c.body.get("models") or []


    parsed, bad = [], []
    for i, j in enumerate(items):
        try:
            m = QuantModel.from_json(j)
            c.store._path(m.id)      # id 合法性走 ModelStore 唯一构造点, 不另写一套正则
            parsed.append(m)
        except Exception as e:
            bad.append(f"models[{i}](id={(j or {}).get('id')!r}): {e}")
    # 产物只出计划不落盘(白名单 + base64 + sha256 自洽), 详见 model_artifacts.plan_restore
    art_plan = _ma.plan_restore(c.dd, c.body.get("artifacts") or {})
    if bad or art_plan["errors"]:
        logger.error("import_native 整批拒绝(未写入任何文件): 模型 %s 产物 %s",
                     bad, art_plan["errors"])
        raise HTTPException(status_code=400, detail={
            "task": c.task, "status": "rejected", "model_errors": bad,
            "artifact_errors": art_plan["errors"],
            "note": "校验未通过, **未写入任何文件**(模型与权重都没动)"})
    # 全验通过才落盘。产物在前, 否则模型先可见但跑不了。
    art_res = _ma.apply_restore(art_plan)
    saved, incomplete = [], {}
    demoted: dict[str, str] = {}   # 上架闸降级(与 api/models.py 导入路径同一真源)
    for m in parsed:
        try:
            # 给导入的模型写上它那份产物的 digest(老备份没自带 digest 时才补;
            # 自带的原样保留 —— 声明了哪份就是哪份, 替它改写等于伪造来源)
            _ma.attach_digests(m, art_res["digests"])
            # 上架闸: 上传 JSON 里的 listed/status 是外部输入, 带 live 不支持的
            # 执行参数就降级为不可交易(不拒收 —— 备份恢复丢数据代价更大)。
            from app.services.quant_models import demote_if_not_listable
            _d = demote_if_not_listable(m)
            if _d:
                demoted[m.id] = _d
            c.store.save(m)
            saved.append(m.name)
            miss = [a["name"] for a in _ma.describe(c.dd, m) if not a["found"]]
            if miss:
                # 不静默: 存进去了但跑不起来, 必须让调用方看见
                incomplete[m.id] = miss
                logger.error("import_native: 模型 %s 缺外部产物 %s —— 已保存但**无法运行**",
                             m.id, miss)
        except Exception as e:
            logger.warning("import_native 单模型失败: %s", e)
    if demoted:
        logger.warning("import_native: %d 个模型因上架闸降级为不可交易 %s",
                       len(demoted), list(demoted)[:10])
    return {"task": c.task, "imported": len(saved), "names": saved,
            "artifacts": art_res, "incomplete_models": incomplete,
            "demoted_models": demoted,
            "note": (("⚠️ 上列模型缺权重文件, 已保存但**无法运行** —— "
                      "导出时请带 include_artifacts=true 重新备份" if incomplete else "")
                     + ("" if not demoted else
                        f" ⚠️ {len(demoted)} 个模型带 live 不支持的执行参数, 已保存但"
                        "**降级为不可交易**, 详见 demoted_models"))}


@register("dsr_backfill")
def dsr_backfill(c: Ctx) -> dict:


    def _dsr_fn(ctx):
        import gc
        import time as _time
        from datetime import date as _dt3
        from datetime import timedelta as _td3

        from app.backtest.engine import BacktestEngine
        from app.backtest.strategy import StrategyBacktestService
        from app.services.quant_models import (
            dsr_backfill_targets,
            evaluate_model,
            evaluation_failed,
        )
        svc = StrategyBacktestService(BacktestEngine(c.request.app.state.repo), c.eng)
        today = _dt3.today()
        targets, skipped_unsupported = dsr_backfill_targets(c.store.list(), c.eng, limit=10)
        logger.info("dsr_backfill: 本批 %d 个DSR未知模型开始重新回测(限流版), "
                   "另有 %d 个因引擎类型不支持通用回测跳过(留在未知)…",
                   len(targets), skipped_unsupported)
        ok = 0
        for i, m in enumerate(targets, 1):
            ctx.progress("dsr_backfill", int(100 * (i - 1) / max(1, len(targets))),
                         f"重评 {i}/{len(targets)} {m.name[:16]}")
            try:
                import psutil  # type: ignore[import-untyped]
                if psutil.virtual_memory().percent > 85:
                    logger.warning("dsr_backfill: 内存 >85%%, 提前停止(已跑 %d)", i - 1)
                    break
            except ImportError:
                pass
            try:
                # 沿用模型自己原来的评估窗口(有的话), 不悄悄换一段新区间造成
                # "同一模型两次DSR不可比"; 没有窗口记录的存量模型退回近一年。
                win = m.window or {}
                w_start = _dt3.fromisoformat(win["start"]) if win.get("start") else today - _td3(days=365)
                w_end = _dt3.fromisoformat(win["end"]) if win.get("end") else today
                evaluate_model(m, backtest_service=svc, start=w_start, end=w_end,
                               n_trials=m.metrics.n_trials or 1)


                if evaluation_failed(m):
                    logger.warning("dsr_backfill: %s 回测失败, 不写回(保留原指标, 留在未知): %s",
                                   m.id, m.note)
                    gc.collect()
                    _time.sleep(5)
                    continue
                merged = c.store.update_metrics(m.id, m)
                if merged is None:
                    logger.warning("dsr_backfill: 模型 %s 回测期间已被删除, 未写回", m.id)
                elif merged.metrics.dsr_evaluated is not None:
                    ok += 1
                logger.info("dsr_backfill: %d/%d %s → dsr=%.4f evaluated=%s", i, len(targets),
                           m.name[:20], m.metrics.dsr, m.metrics.dsr_evaluated)
            except Exception as e:
                logger.warning("dsr_backfill %s 失败: %s", m.id, e)
            gc.collect()
            _time.sleep(5)
        logger.info("dsr_backfill: 本批完成 %d/%d 已消除未知(还有剩余可再触发)", ok, len(targets))
        return {"resolved": ok, "batch": len(targets)}
    return _submit_remote(c.task, "dsr_backfill", _dsr_fn,
                          "DSR未知批量重评(限流: 每批10个+GC+间隔), 可取消, 进度见系统日志")


@register("migrate_network_id")
def migrate_network_id(c: Ctx) -> dict:


    import shutil as _shutil

    from app.services.bar_nn_server import list_nn_networks
    dry = str(c.q("dry_run", "true")).lower() not in ("false", "0", "no")
    nets = list_nn_networks(c.dd, c.store)
    if not nets:
        return {"task": c.task, "status": "no_networks",
                "note": "当前没有在跑的NN网络, 无从判断老文件该并到哪个网络下"}
    planned, done, skipped = [], 0, 0
    for net in nets:
        new_id = net["network_id"]
        # 老 key = 该网络下 model_id 排序第一个(旧 network_id_of 的规则)
        old_id = sorted(net["model_ids"])[0]
        for sub, ext in (("live_scores", "*.parquet"), ("live_neurons", "*.json")):
            d = c.dd / "barnn" / sub
            if not d.exists():
                continue
            for f in sorted(d.glob(f"{old_id}_{ext}")):
                suffix = f.name[len(old_id):]
                dst = f.with_name(f"{new_id}{suffix}")
                if dst.exists():
                    skipped += 1
                    continue
                planned.append({"from": f.name, "to": dst.name})
                if not dry:
                    _shutil.copy2(f, dst)
                    done += 1
    return {"task": c.task, "dry_run": dry, "networks": [n["network_id"] for n in nets],
            "planned": planned[:50], "planned_total": len(planned),
            "copied": done, "skipped_existing": skipped,
            "note": ("dry_run: 只列不动, 确认后传 dry_run=false 真的复制"
                     if dry else "已复制; 老文件保留不动, 会在保留期内自然过期")}
