from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from fastapi import HTTPException

from app.api.remote.common import (
    _SYNC_STATE,
    _claim_sync,
    _release_sync,
    _start_sync_worker,
    _submit_remote,
)
from app.api.remote.tasks import Ctx, register

logger = logging.getLogger(__name__)


BAR_NN_GATE = "bar_nn_weights.gate.json"


def _check_weight_gate(src: Path, sha: str) -> tuple[bool, str, dict]:

    gate_path = src.with_name(BAR_NN_GATE)
    if not gate_path.exists():
        return False, f"缺少闸门伴生文件 {BAR_NN_GATE}", {}
    try:
        payload = json.loads(gate_path.read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"闸门文件解析失败: {str(e)[:80]}", {}
    if not isinstance(payload, dict):
        return False, "闸门文件不是对象", {}
    claimed = str(payload.get("sha256", "")).strip().lower()
    if claimed != sha:
        return (False, f"闸门 sha256 与权重内容不符(闸门声明 {claimed[:12] or '空'}, "
                       f"实际 {sha[:12]})", payload)
    if str(payload.get("verdict", "")).strip().upper() != "PASS":
        return False, f"闸门判定非 PASS: {payload.get('verdict')!r}", payload
    from app.services.nn_resolver import PrivateModelUnavailable, private_model_callable
    try:
        validate = private_model_callable("artifacts", "validate_gate")
        if validate(payload) is not True:
            return False, "模型提供方未通过校验", payload
    except PrivateModelUnavailable:
        return False, "未配置本地模型校验组件", payload
    return True, "PASS", payload


def _absorb_bar_nn_weights(dd, store, *, override_reason: str = "") -> dict:
    '本地导入目录 推来的 NN 权重 → 产物库 + **派生新模型与原模型共存**(Phase A)'
    from app.services import artifact_store
    from app.services import model_artifacts as ma
    from app.services.quant_models import (
        Genome,
        QuantModel,
        is_model_trading,
        new_model_id,
    )
    name = ma.BAR_NN_WEIGHTS
    src = Path(dd) / "vault_incoming" / "ai_analysis" / name
    if not src.exists():
        return {}
    raw = src.read_bytes()
    sha = artifact_store.digest_bytes(raw)
    models = store.list()
    nn = [m for m in models if name in ma.required_artifacts(m)]
    # 幂等判定要看**全部**模型(含上次推送派生出来、还没上架的那些), 否则同一份权重
    # 每推一次就多造一批影子模型。
    if sha in {ma.digest_of(m, name) for m in nn}:
        logger.info("本地导入目录 权重与现有模型相同(%s), 幂等不处理", sha[:12])
        return {"bar_nn_weights": "unchanged"}
    # 准入闸(fail-closed): 不过闸一个字节都不落, 更不派生模型。
    ok, gate_reason, gate = _check_weight_gate(src, sha)
    if not ok and not override_reason:
        logger.error("本地导入目录 权重 %s **拒绝吸收**: %s", sha[:12], gate_reason)
        return {"bar_nn_weights": f"rejected:{sha[:12]}", "bar_nn_gate": gate_reason,
                "bar_nn_gate_note": (
                    "权重未入库、未派生任何模型。请由本地模型提供方生成闸门"
                    f"伴生文件 {BAR_NN_GATE} 后重推; 确需绕过时在 merge_vault 传 "
                    "gate_override_reason(会记进模型谱系与日志)。")}
    if not ok:
        # 绕过是显式行为, 必须留痕到日志 + 每个派生模型的谱系里(事后查得到是谁放的行)
        logger.error("本地导入目录 权重 %s 闸门未过(%s), 但按 override 放行: %s",
                     sha[:12], gate_reason, override_reason)
    gate_record = {"verdict": ("PASS" if ok else "OVERRIDDEN"), "reason": gate_reason,
                   "sha256": sha,
                   **({"override_reason": override_reason} if not ok else {})}
    artifact_store.put(dd, raw)


    from app.services.model_start_date import is_duplicate_model
    parents = [m for m in nn if is_model_trading(m) and not is_duplicate_model(m)]
    if not parents:


        logger.warning("本地导入目录 新权重 %s 已入库, 但无在跑 NN 模型可派生", sha[:12])
        return {"bar_nn_weights": f"stored:{sha[:12]}", "bar_nn_derived": "no_parent"}
    mmdd = time.strftime("%m%d")
    derived = []
    for p in parents:
        g = p.genome
        kid = QuantModel(
            id=new_model_id(),
            name=f"{p.name}(新权重{mmdd}·{sha[:6]})",
            source=p.source,
            genome=Genome(strategy_id=g.strategy_id, params=dict(g.params or {}),
                          holding_days=g.holding_days, max_positions=g.max_positions,
                          max_exposure_pct=g.max_exposure_pct,
                          position_sizing=g.position_sizing, stop_loss=g.stop_loss),

            status="candidate", listed=False,
            initial_capital=p.initial_capital,
            note=f"本地导入目录 推送新权重 {sha[:12]} 自动派生自 {p.id}({p.name}); "
                 f"**未回测未验证未上架**, 指标为空是对的。闸门: {gate_record['verdict']}"
                 f"({gate_reason})。",
            lineage={**(p.lineage or {}), "parent_id": p.id,
                     "derived_from_artifact": sha, "derived_at": mmdd,
                     "weight_gate": gate_record},
        )
        kid.artifact_digests = {name: sha}
        try:
            store.save(kid)
            derived.append({"model_id": kid.id, "name": kid.name, "parent_id": p.id})
        except Exception as e:
            logger.error("派生新权重模型失败(parent=%s): %s", p.id, e)
    logger.warning("本地导入目录 新权重 %s: 派生 %d 个**未上架**候选模型, 原模型未改动",
                   sha[:12], len(derived))
    return {"bar_nn_weights": f"new:{sha[:12]}", "bar_nn_derived": derived}


def _migrate_artifacts_cas(dd, store, *, dry_run: bool) -> dict:
    '一次性迁移: 全局旧权重文件 → 产物库, 存量 NN 模型回填 digest, EMA 桶搬迁'
    from app.services import artifact_store
    from app.services import model_artifacts as ma
    name = ma.BAR_NN_WEIGHTS
    legacy = Path(dd) / name
    out: dict = {"task": "migrate_artifacts_cas", "dry_run": dry_run, "artifact": name}
    if not legacy.exists():
        return {**out, "status": "no_legacy_artifact", "digest": "", "models": [],
                "note": f"本机没有 {name}, 无可迁移(全新部署即为此状态)"}
    raw = legacy.read_bytes()
    sha = artifact_store.digest_bytes(raw)
    out.update(digest=sha, bytes=len(raw),
               already_in_store=artifact_store.exists(dd, sha))
    todo = [m for m in store.list()
            if name in ma.required_artifacts(m) and not ma.digest_of(m, name)]
    out["models"] = [{"model_id": m.id, "name": m.name, "status": m.status,
                      "listed": m.listed, "action": f"artifact_digests[{name}]={sha[:12]}"}
                     for m in todo]

    import json as _json
    spath = Path(dd) / "barnn" / "ema_state.json"
    st = {}
    if spath.exists():
        try:
            st = _json.loads(spath.read_text(encoding="utf-8"))
        except Exception as e:
            out["ema_state_error"] = str(e)[:120]
    ema = st.get("ema") or {}
    need_ema = bool(ema) and sha not in (st.get("ema_by_digest") or {})
    out["ema_bucket"] = ({"action": f"ema → ema_by_digest[{sha[:12]}]",
                          "symbols": len(ema)} if need_ema else
                         {"action": "无需搬迁", "symbols": len(ema)})
    if dry_run:
        out["note"] = "**未落盘**。确认清单无误后不带 dry_run 重跑。"
        return out

    artifact_store.put(dd, raw)
    migrated = []
    for m in todo:
        m.artifact_digests = {**(m.artifact_digests or {}), name: sha}
        try:
            store.save(m)
            migrated.append(m.id)
        except Exception as e:
            out.setdefault("errors", []).append(f"{m.id}: {e}")
    if need_ema:
        from app.services.bar_nn_server import save_ema_state
        buckets = dict(st.get("ema_by_digest") or {})
        buckets[sha] = dict(ema)
        _holds, _hold = st.get("holds"), st.get("hold")
        if _holds is None and _hold is None:
            _holds = {}     # save_ema_state 要求 hold/holds 至少有一个, 否则整个迁移 500
        save_ema_state(dd, {"ema": ema, "holds": _holds, "hold": _hold,
                            "last_day": st.get("last_day", ""),
                            "ema_day": st.get("ema_day", ""), "ema_by_digest": buckets})
    out["migrated"] = migrated
    logger.warning("migrate_artifacts_cas 落库: digest=%s 模型=%s ema搬迁=%s",
                   sha[:12], migrated, need_ema)
    return out


@register("pull_data_vault")
def pull_data_vault(c: Ctx) -> dict:
    import os
    if os.getenv("QT_ENABLE_VAULT_TRIGGER") != "1":
        raise HTTPException(status_code=503, detail="未配置本地数据导入处理程序")
    (Path(c.dd) / ".vault-sync-trigger").write_text(str(time.time()), encoding="utf-8")
    return {"task": c.task, "status": "triggered",
            "note": "本地数据到达后调用 merge_vault 合并"}


@register("merge_vault")
def merge_vault(c: Ctx) -> dict:
    import polars as _pl
    inc = Path(c.dd) / "vault_incoming" / "news"
    if not inc.exists():
        return {"task": c.task, "status": "no_incoming", "note": "先跑 pull_data_vault 并等1-2分钟"}
    nd = Path(c.dd) / "news"
    nd.mkdir(parents=True, exist_ok=True)
    # 直接改写 archive 前必须先把 delta 并进去 —— 否则旧 delta 会盖住本次导入的
    # 同 id 记录(读出口以 delta 为准)。
    from app.services.news_ai import compact_analysis as _compact_ai
    _compact_ai(c.dd)
    merged = {}
    for name, key in (("news.parquet", "id"), ("news_ai.parquet", "news_id")):
        src = inc / name
        if not src.exists():
            continue
        try:
            new_df = _pl.read_parquet(src)
        except Exception as e:
            merged[name] = f"vault副本损坏跳过: {str(e)[:50]}"
            continue
        dst = nd / name
        if dst.exists():
            try:
                old_df = _pl.read_parquet(dst)
                new_df = _pl.concat([old_df, new_df], how="diagonal_relaxed").unique(key, keep="last")
            except Exception as e:
                # 现有文件损坏: 备份.corrupt, 只用 vault 的干净副本(=恢复历史), 不崩。
                logger.warning("%s 损坏, 备份.corrupt 并用vault副本恢复: %s", name, e)
                try:
                    dst.replace(dst.with_suffix(".parquet.corrupt"))
                except Exception:
                    pass
        tmp = dst.with_suffix(".parquet.tmp")   # 原子写
        new_df.write_parquet(tmp)
        tmp.replace(dst)
        merged[name] = new_df.height


    for fname, key in (("intraday_enriched_snapshot.json", "enriched_snapshot"),
                       ("nn_research.json", "nn_research"),
                       ("nn_neurons.json", "nn_neurons"),
                       ("nn_daily_history.json", "nn_daily_history"),
                       ("qfq_factors.parquet", "qfq_factors")):
        fsrc = Path(c.dd) / "vault_incoming" / "ai_analysis" / fname
        if not fsrc.exists():
            continue
        try:
            fdst = Path(c.dd) / fname
            ftmp = fdst.with_suffix(".json.tmp")
            ftmp.write_bytes(fsrc.read_bytes())
            ftmp.replace(fdst)
            merged[key] = "ok"

            if fname == "nn_neurons.json":
                try:
                    import json as _json2
                    as_of = _json2.loads(fdst.read_text(encoding="utf-8")).get("as_of", "")
                    if as_of:
                        hist = Path(c.dd) / "nn_neurons_hist"
                        hist.mkdir(exist_ok=True)
                        (hist / f"{as_of}.json").write_bytes(fdst.read_bytes())
                except Exception as e2:
                    logger.debug("nn_neurons 归档失败: %s", e2)
        except Exception as e:
            merged[key] = f"复制失败: {str(e)[:50]}"


    merged.update(_absorb_bar_nn_weights(
        c.dd, c.store, override_reason=str(c.body.get("gate_override_reason") or "").strip()))
    logger.info("merge_vault 完成: %s", merged)
    return {"task": c.task, "status": "ok", "merged": merged}


@register("migrate_artifacts_cas")
def migrate_artifacts_cas(c: Ctx) -> dict:


    dry = str(c.body.get("dry_run", c.q("dry_run", ""))).lower() in ("1", "true", "yes")
    return _migrate_artifacts_cas(c.dd, c.store, dry_run=dry)


@register("data_status")
def data_status(c: Ctx) -> dict:
    repo = c.request.app.state.repo
    out = {"task": c.task}
    try:
        r = repo.execute_one("SELECT COUNT(*), COUNT(DISTINCT symbol), MIN(date), MAX(date) FROM kline_daily")
        out["kline_daily"] = {"rows": r[0], "symbols": r[1], "min_date": str(r[2] or ""), "max_date": str(r[3] or "")}
    except Exception as e:
        out["kline_daily"] = {"error": str(e)}
    # enriched 真实位置是 data/kline_daily_enriched/**, 通过视图查行数最准
    from pathlib import Path as P
    try:
        er = repo.execute_one("SELECT COUNT(*), COUNT(DISTINCT date), MAX(date) FROM kline_enriched")
        out["enriched_view"] = {"rows": er[0], "dates": er[1], "max_date": str(er[2] or "")}
    except Exception as e:
        out["enriched_view"] = {"error": str(e)[:150]}
    try:
        ed = P(c.dd) / "kline_daily_enriched"
        out["enriched_files"] = len(list(ed.glob("**/*.parquet"))) if ed.exists() else 0
    except Exception:
        out["enriched_files"] = -1
    out["sync_running"] = _SYNC_STATE["running"]
    # 新闻/AI 覆盖 + 评分分布(验证游资提示词产出的 score 合理, 非全0)
    try:

        from app.services.news_ai import load_analysis
        from app.services.news_sync import load_news
        news_rows = ai_rows = 0
        news_range = score_stats = None
        ndf = load_news(c.dd)   # archive+delta 合并(梳理P2)
        if not ndf.is_empty():
            news_rows = ndf.height
            if "time" in ndf.columns and ndf.height:
                news_range = [str(ndf["time"].min())[:10], str(ndf["time"].max())[:10]]
        adf = load_analysis(c.dd)   # 唯一读出口(archive+delta)
        if not adf.is_empty():
            ai_rows = adf.height
            if "score" in adf.columns and adf.height:
                s = adf["score"]
                score_stats = {"min": float(s.min()), "max": float(s.max()),
                               "mean": round(float(s.mean()), 2),
                               "nonzero_pct": round(float((s > 0).sum()) / adf.height * 100, 1)}
        out["news"] = {"news_rows": news_rows, "ai_rows": ai_rows,
                       "news_date_range": news_range, "score_stats": score_stats}
    except Exception as e:
        out["news"] = {"error": str(e)[:150]}
    return out


@register("sync_floats")
def sync_floats(c: Ctx) -> dict:
    # 流通股本回填(必盈指标3t反推)→ instruments → enriched全量重算。
    # 换手率因子(缩量连板等36个基座零数据)的解药 —— backfill服务曾无人接线。
    def _floats_fn(ctx):
        from app.services.biying_floats import backfill_float_shares, merge_into_instruments
        repo = c.request.app.state.repo
        rows = repo.execute_all(
            """SELECT symbol, SUM(volume) FROM (
                 SELECT symbol, volume, date,
                        ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
                 FROM kline_daily) WHERE rn <= 3 GROUP BY symbol""")
        vol3 = {r[0]: float(r[1] or 0) for r in rows if r[1]}
        anchor = repo.execute_one("SELECT MAX(date) FROM kline_daily")[0]
        anchor_ymd = str(anchor).replace("-", "")[:8]
        logger.info("sync_floats: %d 只, 锚定 %s, 开始反推流通股本…", len(vol3), anchor_ymd)
        floats = backfill_float_shares(vol3, anchor_ymd)
        # 写事务(评审R3 #3): instruments 写入 + enriched 重算整体持写锁, 与调度器互斥
        from app.indicators.pipeline import _PIPELINE_WRITE_LOCK, run_pipeline
        with _PIPELINE_WRITE_LOCK:
            n = merge_into_instruments(repo.store.data_dir, floats)
            logger.info("sync_floats: 反推成功 %d 只, 已并入 instruments; 开始全量重算 enriched…", n)
            run_pipeline()
        repo.refresh_cache()
        logger.info("sync_floats: 完成(enriched已重算, 换手率因子生效)")
        return {"floats": n}
    return _submit_remote(c.task, "sync_floats", _floats_fn,
                          "流通股本回填+enriched全量重算, 进度见系统日志")


@register("sync_index")
def sync_index(c: Ctx) -> dict:
    # 核心指数日K(必盈)+污染清理
    def _idx_fn(ctx):
        from app.services.index_sync import (
            sync_core_index_daily_biying,
            sync_index_instruments,
        )
        try:
            ni = sync_index_instruments(c.request.app.state.repo, pull_index=True, pull_etf=False)
            logger.info("sync_index_instruments 完成: %d 只", ni)
        except Exception as _ie:
            logger.warning("sync_index_instruments 失败: %s", _ie)
        n = sync_core_index_daily_biying(c.request.app.state.repo)
        c.request.app.state.repo.refresh_cache()
        logger.info("sync_index 完成: 日K %d 行", n)
        return {"index_rows": n}
    return _submit_remote(c.task, "sync_index", _idx_fn, "指数标的列表+核心指数日K同步")


@register("refetch_daily_full")
def refetch_daily_full(c: Ctx) -> dict:


    if not _claim_sync():
        return {"task": c.task, "status": "already_running"}

    def _refetch_worker():
        from app.jobs.daily_pipeline import _PIPELINE_WRITE_LOCK
        try:
            from datetime import date as _date
            from datetime import datetime as _dt
            from datetime import timedelta as _td

            from app.indicators.pipeline import run_pipeline
            from app.jobs.daily_pipeline import _resolve_universe
            from app.services import kline_sync
            repo = c.request.app.state.repo
            capset = c.request.app.state.capabilities
            universe = _resolve_universe(capset, repo)
            start = _date.today() - _td(days=400)   # 覆盖现有~1年日K
            logger.info("全量重拉日K(补pc)开始: %d 只, 起 %s", len(universe), start)
            # 写锁: 与调度器盘后管道互斥, 杜绝并发写 daily/enriched
            with _PIPELINE_WRITE_LOCK:
                n = kline_sync.sync_and_persist_daily_batch(
                    universe, repo, capset,
                    start_date=_dt.combine(start, _dt.min.time()),
                    end_date=_dt.combine(_date.today(), _dt.min.time()))
                repo.refresh_cache()
                logger.info("日K重拉完成 %d 行, 开始 rebuild enriched…", n)
                m = run_pipeline()   # 全量重算 enriched(用新日K的pc算change_pct)
            repo.refresh_cache()
            from app.api.overview import invalidate_overview_cache
            invalidate_overview_cache()
            logger.info("日K重拉+enriched重算完成: 日K%d行 enriched%d行", n, m)
        except Exception as e:
            logger.warning("全量重拉日K失败: %s", e)
        finally:
            _release_sync()
    _start_sync_worker(_refetch_worker)
    return {"task": c.task, "status": "started",
            "note": "已后台全量重拉日K(补pc)+重算enriched(修除权日change_pct), 进度见系统日志"}


@register("rebuild_enriched")
def rebuild_enriched(c: Ctx) -> dict:


    if not _claim_sync():
        return {"task": c.task, "status": "already_running"}

    def _rebuild_worker():
        from app.jobs.daily_pipeline import _PIPELINE_WRITE_LOCK
        try:
            from app.indicators.pipeline import run_pipeline
            logger.info("远程触发 enriched 全量重算开始…")
            with _PIPELINE_WRITE_LOCK:   # 与调度器盘后管道互斥
                n = run_pipeline()   # 全量: 重算所有日期分区, 覆盖污染分区
            c.request.app.state.repo.refresh_cache()
            from app.api.overview import invalidate_overview_cache
            invalidate_overview_cache()
            logger.info("enriched 全量重算完成: %s 行", n)
        except Exception as e:
            logger.warning("enriched 全量重算失败: %s", e)
        finally:
            _release_sync()
    _start_sync_worker(_rebuild_worker)
    return {"task": c.task, "status": "started",
            "note": "已后台开始 enriched 全量重算(覆盖被实时残表污染的历史分区), 进度见系统日志"}


@register("sync_pipeline")
@register("sync_all")
@register("sync_kline")
def sync_bundle(c: Ctx) -> dict:
    # 后台线程跑完整盘后管道(同步维表→标的池→日K首年回填→enriched)。
    # 耗时长(视数据量数分钟起), 不阻塞HTTP; 进度看 system_logs。防重入。
    if not _claim_sync():
        return {"task": c.task, "status": "already_running",
                "note": "已有一个数据同步在跑, 进度见系统日志"}

    def _worker():
        try:
            from app.jobs import daily_pipeline
            logger.info("远程触发盘后数据管道开始…")
            # run_now 内部已用 _PIPELINE_WRITE_LOCK(blocking=False)防并发写
            from app.services import pipeline_trace
            res = daily_pipeline.run_now(c.request.app.state.repo, c.request.app.state.capabilities,
                                         on_progress=pipeline_trace.make_callback(c.dd))
            # 与 /api/pipeline/run 对齐: 落盘后重建 Polars 内存缓存
            # (曾缺失 → 管道跑完梯队/看板仍读旧缓存显示旧数据)
            c.request.app.state.repo.refresh_cache()
            logger.info("远程数据管道完成: %s", str(res)[:300])
        except Exception as e:
            logger.warning("远程数据管道失败: %s", e)
        finally:
            _release_sync()
    _start_sync_worker(_worker)
    return {"task": c.task, "status": "started",
            "note": "已在后台开始盘后数据管道(日K回填+enriched), 进度见系统日志"}


@register("fetch_today_min5")
def fetch_today_min5(c: Ctx) -> dict:
    # bar级NN live 两段式①: 后台拉全市场当日bar(~2分钟, 同步会撞CF 100s超时→524)。
    from app.config import settings as _cfg
    from app.data_providers.registry import get_provider
    from app.services.bar_nn_live import start_fetch_today_min5
    prov = get_provider(getattr(_cfg, "data_provider", "biying"))
    return {"task": c.task, **start_fetch_today_min5(c.request.app.state.repo, prov, c.dd)}


@register("get_today_min5")
def get_today_min5(c: Ctx) -> dict:
    # bar级NN live 两段式②: 取当日bar(parquet_b64); 未就绪 pending。
    from app.services.bar_nn_live import read_today_min5
    return {"task": c.task, **read_today_min5(c.dd)}


@register("storage_probe")
def storage_probe(c: Ctx) -> dict:


    import shutil as _sh
    dd_p = Path(c.dd)

    def _stat(files: list) -> dict:
        sizes = [f.stat().st_size for f in files if f.is_file()]
        n = len(sizes)
        total = sum(sizes)
        return {"files": n, "total_mb": round(total / 1024 / 1024, 2),
                "avg_kb": round(total / n / 1024, 1) if n else 0.0,
                "max_kb": round(max(sizes) / 1024, 1) if n else 0.0}

    barnn = dd_p / "barnn"
    # 5分钟K归档: 每份 = 全市场当日 5 分钟 bar, 是"对齐保留期"要算的大头
    bars = sorted(barnn.glob("bars_*.parquet")) if barnn.exists() else []
    # 逐日体积(判断"每天一份"是否稳定, 波动大的话按均值外推会失真)
    per_bar = [{"file": f.name, "mb": round(f.stat().st_size / 1024 / 1024, 2)}
               for f in bars]
    groups = {
        "bars_5min_archive": _stat(bars),
        "live_scores": _stat(list((barnn / "live_scores").glob("*.parquet"))
                             if (barnn / "live_scores").exists() else []),
        "live_neurons": _stat(list((barnn / "live_neurons").glob("*.json"))
                              if (barnn / "live_neurons").exists() else []),
        "daily_scores": _stat(list((barnn / "scores").glob("*.parquet"))
                              if (barnn / "scores").exists() else []),
    }
    try:
        du = _sh.disk_usage(str(dd_p))
        disk = {"total_gb": round(du.total / 1024 ** 3, 2),
                "used_gb": round(du.used / 1024 ** 3, 2),
                "free_gb": round(du.free / 1024 ** 3, 2),
                "free_pct": round(du.free / du.total * 100, 1)}
    except OSError as e:
        disk = {"error": str(e)[:200]}
    return {"task": c.task, "disk": disk, "groups": groups,
            "bars_per_day": per_bar,
            "note": "只读盘点, 不删不改。bars_per_day 用于判断逐日体积是否稳定"}


@register("artifact_gc")
def artifact_gc(c: Ctx) -> dict:


    from app.services import artifact_store as _art
    # 默认 true: 这个入口本来就只有 dry-run 一种模式, 默认值不该是"要删"
    dry = str(c.q("dry_run", True)).lower() not in ("0", "false", "no")
    if not dry:
        raise HTTPException(status_code=400, detail={
            "task": c.task, "status": "refused",
            "note": "本任务**只列不删**: 权重 360KB 量级, 自动删除的风险(删掉某个"
                    "模型正在用的那份 = 该模型静默停摆)远大于收益。请照清单人工核对"
                    "后手动删除。"})
    _models = c.store.list()
    refs = {sha for m in _models
            for sha in (getattr(m, "artifact_digests", None) or {}).values() if sha}
    orphans = _art.unreferenced(c.dd, refs)
    return {"task": c.task, "dry_run": True,
            "dir": f"{_art.ARTIFACTS_DIRNAME}/",
            "total": len(_art.list_digests(c.dd)),
            "referenced": len(refs),
            "unreferenced": orphans,
            "unreferenced_bytes": sum(int(o.get("bytes") or 0) for o in orphans),
            "note": "**只列不删**。清单里的产物没有任何模型的 artifact_digests 指向"
                    "它们, 但仍可能是刚推送还没派生模型的新权重 —— 删之前先对一遍。"}
