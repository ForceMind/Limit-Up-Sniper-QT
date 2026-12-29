'盘后管道 + 盘前维表同步'
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import polars as pl
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.datacore.capabilities import Cap, CapabilitySet
from app.datacore.client import legacy_quote_channel_available
from app.datacore.pools import DEMO_SYMBOLS, get_pool
from app.datacore.repository import KlineRepository
from app.indicators.pipeline import _PIPELINE_WRITE_LOCK, run_pipeline
from app.services import daily_sync_guard as _g
from app.services import index_sync, instrument_sync, kline_sync, memory_trim, ops_notify
from app.services import preferences as _prefs

logger = logging.getLogger(__name__)

ProgressCb = Callable[..., None]


def _noop(stage: str, pct: int, msg: str, **kwargs) -> None:
    pass


def _invalidate(table: str | None = None) -> None:
    """stage 写完调用,让 /api/data/status 只重算被影响的那张表。"""
    from app.services.data_cache import invalidate_data_cache
    invalidate_data_cache(table)


def _resolve_universe(capset: CapabilitySet, repo: KlineRepository | None = None) -> list[str]:

    base: set[str] = set()
    d = Path(settings.data_dir)
    inst_path = d / "instruments" / "instruments.parquet"
    if inst_path.exists():
        try:
            inst = pl.read_parquet(inst_path, columns=["symbol"])
            base.update(inst["symbol"].to_list())
        except Exception as e:
            logger.warning("instruments 维表补充标的池失败: %s", e)

    if repo is not None:
        try:
            rows = repo.execute_all("SELECT DISTINCT symbol FROM kline_daily")
            base.update(r[0] for r in rows if r and r[0])
        except Exception as e:
            logger.warning("kline_daily 补充标的池失败: %s", e)
    base.update(get_pool("watchlist"))
    if not base:
        base.update(DEMO_SYMBOLS)
    return sorted(base)


def run_instruments_sync(repo: KlineRepository) -> dict:
    """盘前同步个股维表。"""
    rows = instrument_sync.sync_instruments(repo.store.data_dir)
    _refresh_instruments_view(repo)
    _invalidate("instruments")
    return {"instruments_rows": rows}


def run_now(
    repo: KlineRepository,
    capset: CapabilitySet,
    on_progress: ProgressCb | None = None,
) -> dict:
    '立即执行一次盘后管道,支持进度回调'
    emit = on_progress or _noop


    if not _PIPELINE_WRITE_LOCK.acquire(blocking=False):
        raise RuntimeError("已有盘后管道正在写数据, 拒绝并发写入")
    try:
        return _run_now_locked(repo, capset, emit)
    finally:
        _PIPELINE_WRITE_LOCK.release()


def _run_now_locked(repo, capset, emit) -> dict:
    skipped: list[str] = []

    # Step 0: 先同步个股维表, 再解析标的池 — 确保标的池基于最新 instruments
    emit("sync_instruments", 2, "同步个股维表…")
    inst_rows = instrument_sync.sync_instruments(repo.store.data_dir)
    if inst_rows > 0:
        _refresh_instruments_view(repo)
    emit("sync_instruments", 8, f"个股维表同步完成,{inst_rows} 只标的")
    _invalidate("instruments")

    emit("resolve_universe", 9, "解析标的池…")
    universe = _resolve_universe(capset, repo)
    emit("resolve_universe", 10, f"标的池规模:{len(universe)} 只")


    from datetime import date as _date
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    latest_daily = repo.latest_daily_date()
    today = _date.today()
    today_exists = latest_daily and latest_daily >= today
    new_daily_days = 0
    # 日K范围拉取的起点(分支3补缺口/分支4首次); 实时增量/跳过时为 None。
    # 供 Step 1.5 除权因子回溯范围对齐: 范围拉取→用日K范围, 非范围→最近N天兜底。
    daily_range_start: _date | None = None

    # A 股日K拉取开关(默认开);关闭时跳过日K同步,保留已有数据
    pull_a_share = _prefs.get_pipeline_pull_a_share()
    if not pull_a_share:
        emit("sync_daily", 45, "已跳过 A 股日K同步(拉取内容未勾选)")
        logger.info("sync_daily: 已跳过 (pipeline_pull_a_share=False)")
    elif today_exists and capset.has(Cap.QUOTE_POOL) and legacy_quote_channel_available():


        emit("sync_daily", 12, f"获取日K [{today} ~ {today}] 实时行情…")
        written_daily = kline_sync.sync_daily_by_quotes(repo)
        new_daily_days = 1
        emit("sync_daily", 45, f"日K 完成,{written_daily} 只标的")
        logger.info("sync_daily: [%s ~ %s] 实时行情覆写, %d 只标的", today, today, written_daily)
    elif latest_daily:


        start_date = _g.heal_start(repo, latest_daily)
        daily_range_start = start_date
        emit("sync_daily", 12, f"获取日K [{start_date} ~ {today}]…")
        logger.info("sync_daily: [%s ~ %s] %s", start_date, today,
                    "刷新当日" if today_exists else "补齐缺口")

        def _daily_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_daily", 12 + int(33 * cur / tot),
                 f"日K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_daily = kline_sync.sync_and_persist_daily_batch(
            universe, repo, capset,
            start_date=_dt.combine(start_date, _dt.min.time()),
            end_date=_dt.combine(today, _dt.min.time()),
            on_chunk_done=_daily_chunk_progress,
        )
        # refresh today(start=today)时 gap_days=0, 但当日数据实际被刷新了 —— 只要
        # 写入了行就至少算 1 天, 否则 enriched 会被"no new daily"误跳过(当日指标残缺)
        gap_days = (today - start_date).days
        new_daily_days = max(gap_days, 1 if written_daily else 0)
        emit("sync_daily", 45, f"日K 完成,覆盖 {max(gap_days, 1)} 天({written_daily} 行)")
        logger.info("sync_daily: [%s ~ %s] 完成, %d 天, %d 行",
                    start_date, today, gap_days, written_daily)
    else:
        # 首次：无任何数据 → batch 拉 1 年
        start_date = today - _td(days=365)
        daily_range_start = start_date
        emit("sync_daily", 12, f"获取日K [{start_date} ~ {today}]…")
        logger.info("sync_daily: [%s ~ %s] 首次拉取", start_date, today)

        def _daily_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_daily", 12 + int(33 * cur / tot),
                 f"日K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_daily = kline_sync.sync_and_persist_daily_batch(
            universe, repo, capset,
            start_date=_dt.combine(start_date, _dt.min.time()),
            end_date=_dt.combine(today, _dt.min.time()),
            on_chunk_done=_daily_chunk_progress,
        )
        new_daily_days = 365
        emit("sync_daily", 45, "日K 完成")
        logger.info("sync_daily: [%s ~ %s] 完成", start_date, today)
    _invalidate("daily")
    if pull_a_share:
        from app.services.trade_calendar import is_trading_day as _is_td
        if _is_td(today, data_dir=repo.store.data_dir):
            try:
                _g.ensure_day_ready(repo, today)
            except _g.DailyNotReady as e:
                emit("sync_daily", 45, f"日K 未发布完整: {e}")
                logger.warning("sync_daily: %s", e)
                raise
    memory_trim.trim_async("管道日K同步后")   # 日K同步 + 内存缓存重建后是内存高峰, 回收分配器没还的碎片


    written_adj = 0
    affected_symbols: list[str] = []
    if capset.has(Cap.ADJ_FACTOR):
        from datetime import datetime, timedelta
        adj_end = datetime.now()
        if daily_range_start is not None:
            adj_start = datetime.combine(daily_range_start, datetime.min.time())
        else:
            # 日K实时增量/跳过时, 除权兜底拉最近 N 天, 覆盖周末/长假/停机期间的新除权事件。
            # 15 天: 覆盖春节/国庆最长约10天长假 + 故障恢复缓冲; sync_adj_factor 内部 merge+unique 幂等, 多拉无副作用。
            adj_start = adj_end - timedelta(days=15)
        adj_start_str = adj_start.strftime("%Y-%m-%d")
        adj_end_str = adj_end.strftime("%Y-%m-%d")
        emit("sync_adj", 50, f"获取除权因子 [{adj_start_str} ~ {adj_end_str}]…")
        logger.info("sync_adj: [%s ~ %s] 开始", adj_start_str, adj_end_str)

        def _adj_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_adj", 50 + int(10 * cur / tot),
                 f"除权因子批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_adj, affected_symbols = kline_sync.sync_adj_factor(
            universe, repo, capset,
            start_time=adj_start, end_time=adj_end,
            on_chunk_done=_adj_chunk_progress,
        )
        if affected_symbols:
            _refresh_single_view(repo, "adj_factor")
            emit("sync_adj", 60, f"除权因子完成,新增 {len(affected_symbols)} 只个股")
            logger.info("sync_adj: [%s ~ %s] 完成, %d 只标的", adj_start_str, adj_end_str, len(affected_symbols))
        else:
            emit("sync_adj", 60, "除权因子完成,无新增")
            logger.info("sync_adj: [%s ~ %s] 无新增因子", adj_start_str, adj_end_str)
        _invalidate("adj_factor")
    else:
        skipped.append("sync_adj")
        logger.info("sync_adj 已跳过: 无 ADJ_FACTOR 能力")


    enriched_dir = repo.store.data_dir / "kline_daily_enriched"
    enriched_exists = enriched_dir.exists() and any(enriched_dir.glob("date=*"))
    daily_dir = repo.store.data_dir / "kline_daily"

    # 残缺分区自愈: 今日日K刚被刷新, 但 enriched 今日分区行数远少于日K今日行数
    # (如管道被重启打断只算了几只) —— 目录都在, 下方"新日期"判定看不出来, 会误
    # 跳过。删掉残缺分区, 让增量逻辑把今日当新日期重算。
    if new_daily_days and enriched_exists:
        try:
            _t = today.isoformat()
            _dp, _ep = daily_dir / f"date={_t}", enriched_dir / f"date={_t}"
            if _dp.exists() and _ep.exists():
                _dn = repo.execute_one(
                    f"SELECT COUNT(DISTINCT symbol) FROM read_parquet('{_dp.as_posix()}/*.parquet')")[0]
                _en = repo.execute_one(
                    f"SELECT COUNT(DISTINCT symbol) FROM read_parquet('{_ep.as_posix()}/*.parquet')")[0]
                if _dn and _en < _dn * 0.5:
                    import shutil as _sh
                    _sh.rmtree(_ep)
                    logger.warning("enriched 今日分区残缺(%d/%d 只), 已删除待重算", _en, _dn)
        except Exception as _e:
            logger.debug("残缺分区检测失败(忽略): %s", _e)

    daily_days = len(list(daily_dir.glob("date=*"))) if daily_dir.exists() else 0
    prev_enriched_days = len(list(enriched_dir.glob("date=*"))) if enriched_exists else 0


    forward_incremental = False
    backward_extension = False

    if enriched_exists:
        from datetime import timedelta as _td
        daily_dates = sorted(d.stem.split("=")[1] for d in daily_dir.glob("date=*"))
        enriched_all = sorted(d.stem.split("=")[1] for d in enriched_dir.glob("date=*"))
        _recent3 = {(today - _td(days=i)).isoformat() for i in range(3)}
        enriched_done = set(enriched_all) - _recent3
        earliest_enriched = enriched_all[0]
        new_dates = set(daily_dates) - enriched_done
        if new_dates:
            # 有新日期早于 enriched 最早日期 → 往前扩展(除权链需全量)
            if any(d < earliest_enriched for d in new_dates):
                backward_extension = True
            else:
                forward_incremental = True   # 新日期/最近3天重算 → 增量

    def _enriched_batch_progress(cur: int, tot: int) -> None:
        emit("compute_enriched", 65 + int(23 * cur / tot),
             f"计算指标 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)

    if not enriched_exists or backward_extension:
        # 首次 或 往前扩展 → 全量
        emit("compute_enriched", 65, "全量计算 enriched…")
        logger.info("compute_enriched: 全量重建 (first=%s, backward=%s, daily=%d, enriched=%d)",
                    not enriched_exists, backward_extension, daily_days, prev_enriched_days)
        written_enriched = run_pipeline(on_batch_done=_enriched_batch_progress)
        new_enriched_days = len(list(enriched_dir.glob("date=*")))
        emit("compute_enriched", 88, f"enriched 完成,覆盖 {new_enriched_days} 天")
        logger.info("compute_enriched: 全量重建完成, %d 天", new_enriched_days)
    elif forward_incremental:
        # 往后新增日期: 增量补新区块 + 受影响个股全日期重算
        symbols_to_recompute = list(set(affected_symbols)) if affected_symbols else []
        emit("compute_enriched", 65,
             f"增量计算 enriched (新日期 + {len(symbols_to_recompute)} 只个股重算)…"
             if symbols_to_recompute else "增量计算 enriched (新日期)…")
        logger.info("compute_enriched: 新日期增量, %d 只标的待重算",
                    len(symbols_to_recompute))
        written_enriched = run_pipeline(
            new_dates_only=True,
            symbols=symbols_to_recompute or None,
            on_batch_done=_enriched_batch_progress,
        )
        new_enriched_days = len(list(enriched_dir.glob("date=*")))
        emit("compute_enriched", 88, f"enriched 完成,覆盖 {new_enriched_days} 天")
        logger.info("compute_enriched: 新日期增量完成, %d 天", new_enriched_days)
    elif affected_symbols:
        # 无新日期,仅除权因子变更 → 只重算受影响个股的全部日期
        emit("compute_enriched", 65, f"增量计算 enriched ({len(affected_symbols)} 只个股)…")
        logger.info("compute_enriched: adj_factor 增量, %d 只标的", len(affected_symbols))
        written_enriched = run_pipeline(symbols=affected_symbols, on_batch_done=_enriched_batch_progress)
        emit("compute_enriched", 88, f"enriched 完成,{len(affected_symbols)} 只个股")
    else:
        written_enriched = 0
        logger.info("compute_enriched: 跳过 (无新增日K, adj_factor 无变化)")
    _refresh_single_view(repo, "kline_enriched")
    _invalidate("enriched")

    # Step 2.3: 指数 / ETF 同步 — 物理分开存储；ETF 可复权，指数不复权。
    written_index_daily = 0
    written_etf_daily = 0
    index_count = 0
    etf_count = 0
    etf_adj_symbols = 0
    pull_index = _prefs.get_pipeline_pull_index()
    pull_etf = _prefs.get_pipeline_pull_etf()

    if capset.has(Cap.KLINE_DAILY_BATCH) and (pull_index or pull_etf):
        _types = []
        if pull_index:
            _types.append("指数")
        if pull_etf:
            _types.append("ETF")
        emit("sync_index", 88, f"同步{'+'.join(_types)}日K…")
        # 子阶段进度分配: 88.0(开始) → 89.0(完成), 指数占前半, ETF 占后半
        try:
            if pull_index:
                # 必盈路径: 核心指数白名单(维表同步依赖旧上游已移除; 白名单
                # 覆盖用户端指数条与市场宽度所需)。增量: 从已有最新日期算天数。
                emit("sync_index", 88, "同步核心指数日K(必盈)…")
                index_dir = repo.store.data_dir / "kline_index_enriched"
                index_dates = sorted(
                    d.name[5:] for d in index_dir.glob("date=*")
                    if d.is_dir() and d.name.startswith("date=")
                ) if index_dir.exists() else []
                _days = ((today - _date.fromisoformat(index_dates[-1])).days + 3
                         if index_dates else 400)
                written_index_daily = index_sync.sync_core_index_daily_biying(repo, days=_days)
                emit("sync_index", 88, f"指数日K完成,{written_index_daily} 行")
                _invalidate("index_instruments")
                _invalidate("index_daily")
                _invalidate("index_enriched")

            if pull_etf:
                emit("sync_index", 88, "同步 ETF 维表…")
                etf_count = index_sync.sync_etf_instruments(repo)
                emit("sync_index", 88, f"ETF 维表完成,{etf_count} 只")
                etf_symbols: list[str] = []
                etf_inst = repo.get_etf_instruments()
                if not etf_inst.is_empty() and "symbol" in etf_inst.columns:
                    etf_symbols = sorted(set(etf_inst["symbol"].to_list()))
                if etf_symbols and capset.has(Cap.ADJ_FACTOR):
                    try:
                        emit("sync_index", 88, "同步 ETF 除权因子…")
                        from datetime import datetime, timedelta
                        adj_end = datetime.now()
                        adj_path = repo.store.data_dir / "adj_factor_etf" / "all.parquet"
                        fallback_start = adj_end - timedelta(days=30)
                        adj_start = fallback_start
                        if adj_path.exists():
                            max_date = pl.scan_parquet(adj_path).select(pl.col("trade_date").max()).collect().item()
                            if max_date is not None:
                                if isinstance(max_date, str):
                                    adj_start = datetime.combine(_date.fromisoformat(max_date), datetime.min.time())
                                elif isinstance(max_date, datetime):
                                    adj_start = datetime.combine(max_date.date(), datetime.min.time())
                                else:
                                    adj_start = datetime.combine(max_date, datetime.min.time())
                        _, affected_etfs = index_sync.sync_etf_adj_factor(
                            etf_symbols,
                            repo,
                            capset,
                            start_time=adj_start,
                            end_time=adj_end,
                        )
                        etf_adj_symbols = len(affected_etfs)
                        emit("sync_index", 88, f"ETF 除权因子完成,{etf_adj_symbols} 只")
                    except Exception as e:
                        logger.warning("ETF adj_factor 已跳过: %s", e)
                etf_dir = repo.store.data_dir / "kline_etf_enriched"
                etf_dates = sorted(
                    d.name[5:] for d in etf_dir.glob("date=*")
                    if d.is_dir() and d.name.startswith("date=")
                ) if etf_dir.exists() else []
                etf_start = _date.fromisoformat(etf_dates[-1]) if etf_dates else today - _td(days=365)

                def _etf_chunk(cur: int, tot: int) -> None:
                    emit("sync_index", 88, f"ETF 日K批次 {cur}/{tot}",
                         stage_pct=int(100 * cur / tot) if tot else 100, skip_log=cur < tot)

                written_etf_daily = index_sync.sync_and_persist_etf_daily(
                    repo,
                    capset,
                    start_date=_dt.combine(etf_start, _dt.min.time()),
                    end_date=_dt.combine(today, _dt.min.time()),
                    on_chunk_done=_etf_chunk,
                )
                emit("sync_index", 88, f"ETF 日K完成,{written_etf_daily} 行")
                _invalidate("etf_instruments")
                _invalidate("etf_daily")

            repo.refresh_index_views()
            emit(
                "sync_index",
                89,
                f"同步完成,指数 {index_count} 只/{written_index_daily} 行, ETF {etf_count} 只/{written_etf_daily} 行"
                + (f", ETF复权 {etf_adj_symbols} 只" if etf_adj_symbols else ""),
            )
        except Exception as e:
            logger.warning("sync_index/etf 失败: %s", e)
            emit("sync_index", 89, f"指数/ETF同步失败:{e}")
    else:
        skipped.append("sync_index")

    # Step 2.5: 分钟 K 同步(可选) — 未启用或无 capability 时静默跳过(不 emit)
    from app.services import preferences
    minute_on = preferences.get_minute_sync_enabled()
    minute_days = preferences.get_minute_sync_days()
    written_minute = 0
    if minute_on and capset.has(Cap.KLINE_MINUTE_BATCH):
        minute_start = today - _td(days=minute_days)
        emit("sync_minute", 90, f"获取分钟K [{minute_start} ~ {today}]…")
        logger.info("sync_minute: [%s ~ %s] 开始", minute_start, today)
        minute_symbols = _g.live_only(_resolve_minute_symbols(capset), repo)   # 退市码回503会打开熔断器, 不请求
        def _minute_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_minute", 90 + int(3 * cur / tot),
                 f"分钟K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_minute = kline_sync.sync_and_persist_minute(
            minute_symbols, repo, capset, days=minute_days,
            on_chunk_done=_minute_chunk_progress,
        )
        minute_dir = repo.store.data_dir / "kline_minute"
        minute_cover_days = len(list(minute_dir.glob("date=*"))) if minute_dir.exists() else 0
        emit("sync_minute", 93, f"分钟K完成,覆盖 {minute_cover_days} 天")
        logger.info("sync_minute: [%s ~ %s] 完成, %d 天", minute_start, today, minute_cover_days)
        _invalidate("minute")
    else:
        skipped.append("sync_minute")
        if minute_on:
            logger.info("sync_minute 已跳过: 无 KLINE_MINUTE_BATCH 能力")
        else:
            logger.info("sync_minute 已跳过: 用户未启用")

    # Step 3: 刷新视图
    emit("refresh_views", 95, "刷新 DuckDB 视图…")
    _refresh_views(repo)

    emit("done", 100, "完成")
    _invalidate(None)  # 兜底:全清

    return {
        "universe_size": len(universe),
        "daily_days": new_daily_days,
        "adj_factor_symbols": len(affected_symbols),
        "enriched_days": written_enriched,
        "index_count": index_count,
        "index_daily_rows": written_index_daily,
        "etf_count": etf_count,
        "etf_daily_rows": written_etf_daily,
        "etf_adj_factor_symbols": etf_adj_symbols,
        "minute_rows": written_minute,
        "skipped_stages": skipped,
    }


def _refresh_views(repo: KlineRepository) -> None:
    """刷新所有 DuckDB 视图。"""
    d = repo.store.data_dir.as_posix()
    views = {
        "kline_daily": f"{d}/kline_daily/**/*.parquet",
        "kline_enriched": f"{d}/kline_daily_enriched/**/*.parquet",
        "kline_index_daily": f"{d}/kline_index_daily/**/*.parquet",
        "kline_index_enriched": f"{d}/kline_index_enriched/**/*.parquet",
        "kline_etf_daily": f"{d}/kline_etf_daily/**/*.parquet",
        "kline_etf_enriched": f"{d}/kline_etf_enriched/**/*.parquet",
        "kline_etf_minute": f"{d}/kline_etf_minute/**/*.parquet",
        "kline_minute": f"{d}/kline_minute/**/*.parquet",
        "adj_factor": f"{d}/adj_factor/**/*.parquet",
        "adj_factor_etf": f"{d}/adj_factor_etf/**/*.parquet",
        "instruments": f"{d}/instruments/**/*.parquet",
        "instruments_index": f"{d}/instruments_index/**/*.parquet",
        "instruments_etf": f"{d}/instruments_etf/**/*.parquet",
    }
    for name, path in views.items():
        try:
            repo.register_parquet_view(name, path)
        except Exception as e:
            logger.warning("刷新视图 %s 失败: %s", name, e)
    repo.store._register_unified_views()


def _refresh_single_view(repo: KlineRepository, name: str) -> None:
    """刷新单个 DuckDB 视图。"""
    d = repo.store.data_dir.as_posix()
    paths = {
        "kline_daily": f"{d}/kline_daily/**/*.parquet",
        "kline_enriched": f"{d}/kline_daily_enriched/**/*.parquet",
        "kline_index_daily": f"{d}/kline_index_daily/**/*.parquet",
        "kline_index_enriched": f"{d}/kline_index_enriched/**/*.parquet",
        "kline_etf_daily": f"{d}/kline_etf_daily/**/*.parquet",
        "kline_etf_enriched": f"{d}/kline_etf_enriched/**/*.parquet",
        "kline_etf_minute": f"{d}/kline_etf_minute/**/*.parquet",
        "kline_minute": f"{d}/kline_minute/**/*.parquet",
        "adj_factor": f"{d}/adj_factor/**/*.parquet",
        "adj_factor_etf": f"{d}/adj_factor_etf/**/*.parquet",
        "instruments": f"{d}/instruments/**/*.parquet",
        "instruments_index": f"{d}/instruments_index/**/*.parquet",
        "instruments_etf": f"{d}/instruments_etf/**/*.parquet",
    }
    path = paths.get(name)
    if not path:
        return
    try:
        repo.register_parquet_view(name, path)
    except Exception as e:
        logger.warning("刷新视图 %s 失败: %s", name, e)


def _resolve_minute_symbols(capset: CapabilitySet) -> list[str]:
    """分钟 K 同步标的 — 与日K共用同一标的池。"""
    return _resolve_universe(capset)


def _refresh_instruments_view(repo: KlineRepository) -> None:
    """单独刷新 instruments 视图。"""
    d = repo.store.data_dir.as_posix()
    try:
        repo.register_parquet_view("instruments", f"{d}/instruments/**/*.parquet")
    except Exception as e:
        logger.warning("刷新 instruments 视图失败: %s", e)


def _run_tracked(fn, job_label: str) -> None:
    """调度触发时包装 JobStore 跟踪，确保同步历史有记录。"""
    from app.services.pipeline_jobs import TaskCancelled, job_store

    job_id, _reused = job_store.create()
    if _reused:
        logger.info("调度管道复用活跃任务 %s, 跳过重复触发", job_id)
        return
    job_store.start(job_id)

    def progress(stage: str, pct: int, msg: str, stage_pct: int | None = None,
                 skip_log: bool = False) -> None:
        # 协作取消(评审R5 D): 取消后立即抛出, 让 fn 在下一个进度点停下, 不再跑后续副作用
        # (旧版 progress 不查取消 → fn 跑完全部副作用, succeed 里才落 cancelled)。
        if job_store.is_cancelled(job_id):
            raise TaskCancelled()
        job_store.progress(job_id, stage, pct, msg, stage_pct=stage_pct, skip_log=skip_log)

    try:
        result = fn(on_progress=progress)
        job_store.succeed(job_id, result)
        logger.info("调度任务 %s 完成: job_id=%s", job_label, job_id)
    except TaskCancelled:
        job_store.mark_cancelled(job_id)
        logger.info("调度任务 %s 已取消: job_id=%s", job_label, job_id)
    except Exception as e:
        job_store.fail(job_id, f"调度任务 {job_label} 执行失败: {str(e)[:160]}")
        ops_notify.alarm("pipeline", f"调度任务失败: {job_label}", f"job_id={job_id}: {e}", key=job_label)


# ================================================================
# 定时复盘 (AI 大盘复盘报告)
# ================================================================

REVIEW_JOB_ID = "scheduled_review"


async def _run_scheduled_review(repo) -> None:
    '定时复盘 job: 流式生成复盘 → 实时推 SSE(开着页面可见) → 落盘归档 → 推飞书'
    import json

    try:
        from app import secrets_store as ss
        from app.services import market_recap_reports

        # AI Key 未配置时跳过(避免每日报错刷日志)
        if not ss.get_ai_key():
            logger.info("定时复盘已跳过: AI key 未配置")
            return

        app_state = _get_app_state()
        quote_service = getattr(app_state, "quote_service", None) if app_state else None
        depth_service = getattr(app_state, "depth_service", None) if app_state else None

        content, meta = await _stream_review_with_retry(repo, quote_service, depth_service)
        if not content:
            logger.warning("定时复盘未生成任何内容 (meta=%s)", meta)
            # 通知前端进入 error 态(若有页面在听)
            if quote_service:
                quote_service.push_review_event(json.dumps(
                    {"type": "error", "message": "复盘生成失败,请稍后手动重试"},
                    ensure_ascii=False))
            return

        # 落盘: 与手动生成完全相同的归档格式
        market_recap_reports.save_report({
            "as_of": meta.get("as_of"),
            "focus": "",
            "content": content,
            "summary": meta.get("summary", ""),
            "emotion_score": meta.get("emotion_score"),
            "emotion_label": meta.get("emotion_label", ""),
        })
        logger.info("定时复盘已归档: as_of=%s", meta.get("as_of"))

        # 通知前端: 生成完成且已归档(archived=true 让前端只刷新列表, 不重复归档)
        if quote_service:
            quote_service.push_review_event(json.dumps(
                {"type": "done", "archived": True}, ensure_ascii=False))

        # 推送到飞书(可选): 运行时读取配置, 用户改设置下次触发即生效。
        # 失败静默降级, 不影响已归档的报告。
        _maybe_push_review(content, meta)
    except Exception as e:
        logger.exception("定时复盘生成失败: %s", e)
        # 兜底: 异常时通知前端停止「生成中」状态, 避免页面卡在 streaming
        try:
            app_state = _get_app_state()
            qs = getattr(app_state, "quote_service", None) if app_state else None
            if qs:
                import json as _json
                qs.push_review_event(_json.dumps(
                    {"type": "error", "message": "复盘生成异常,请稍后手动重试"},
                    ensure_ascii=False))
        except Exception:
            pass


async def _stream_review_with_retry(repo, quote_service, depth_service) -> tuple[str, dict]:
    '流式生成复盘, 每个事件推 SSE + 累积内容'
    import asyncio
    import json

    from app.services.market_recap import recap_market_stream

    max_attempts = 3  # 初次 + 2 次重试
    last_meta: dict = {}
    content_parts: list[str] = []

    for attempt in range(1, max_attempts + 1):
        content_parts = []  # 每次重试重新累积
        failed = False
        try:
            async for evt_json in recap_market_stream(repo, quote_service, depth_service):
                evt = json.loads(evt_json)
                t = evt.get("type")

                # 推给前端(让开着页面的用户实时看到, 与手动一致)
                if quote_service:
                    quote_service.push_review_event(evt_json)

                if t == "meta":
                    last_meta = evt
                elif t == "delta" and evt.get("content"):
                    content_parts.append(evt["content"])
                elif t == "error":
                    failed = True
                    logger.warning("定时复盘流式生成出错 (第 %d/%d 次): %s",
                                   attempt, max_attempts, evt.get("message"))
                    break  # 触发重试
                elif t == "done":
                    # 正常完成
                    return "".join(content_parts), last_meta
            # 流自然结束(无 done 事件)且有内容, 视为成功
            if content_parts and not failed:
                return "".join(content_parts), last_meta
        except Exception as e:
            # LLM 断流等异常(httpx.RemoteProtocolError)落到这里
            failed = True
            logger.warning("定时复盘流式生成异常 (第 %d/%d 次): %s",
                           attempt, max_attempts, e)

        # 失败: 决定是否重试
        if attempt < max_attempts:
            logger.info("定时复盘 3 秒后重试 (第 %d 次 → 第 %d 次)", attempt, attempt + 1)
            # 通知前端: 即将重试, 清空已累积内容重新开始
            if quote_service:
                quote_service.push_review_event(json.dumps(
                    {"type": "retry", "attempt": attempt + 1}, ensure_ascii=False))
            await asyncio.sleep(3)

    # 耗尽重试, 返回已累积内容(可能为空)和最后 meta
    return "".join(content_parts), last_meta


def _maybe_push_review(content: str, meta: dict) -> None:
    '复盘报告归档后, 按 review_push_channels 选定的外部工具逐个推送完整报告'
    try:
        from app.services import preferences, webhook_adapter

        channels = preferences.get_review_push_channels()
        if not channels:
            return

        emotion = f"{meta.get('emotion_label') or ''}".strip()
        as_of = meta.get("as_of") or ""
        subtitle = as_of + (f" · 情绪 {emotion}" if emotion else "")

        for ch in channels:
            if ch == "feishu":
                url = preferences.get_feishu_webhook_url()
                if not url:
                    logger.info("复盘推送(飞书)已跳过: webhook 未配置")
                    continue
                secret = preferences.get_feishu_webhook_secret()
                ok = webhook_adapter.send_feishu_card(
                    url, "涨停狙击手 · 每日复盘", subtitle, content, secret
                )
                logger.info("复盘推送(飞书)%s", "已发送" if ok else "失败")
            # 未来更多渠道在此追加分支
    except Exception as e:
        logger.warning("复盘推送出错: %s", e)


def _register_review_job(scheduler, repo, hour: int, minute: int) -> None:
    '注册/更新定时复盘 job(工作日 mon-fri, Asia/Shanghai)'
    scheduler.add_job(
        _run_scheduled_review,
        args=[repo],
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=hour, minute=minute,
                            timezone="Asia/Shanghai"),
        id=REVIEW_JOB_ID,
        misfire_grace_time=7200,  # 复盘非关键, 允许 2 小时内补跑
        replace_existing=True,
    )


def start_scheduler(repo: KlineRepository, capset: CapabilitySet) -> AsyncIOScheduler:
    '启动调度器'
    from app.services import preferences
    sched = preferences.get_pipeline_schedule()
    inst_sched = preferences.get_instruments_schedule()

    scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    memory_trim.register_job(scheduler)   # 定期归还分配器碎片(见 services/memory_trim.py)

    # 盘前: 同步 instruments（时间由偏好决定）
    def _instruments_task(on_progress=None):
        emit = on_progress or _noop
        emit("sync_instruments", 0, "同步个股维表…")
        result = run_instruments_sync(repo)
        emit("done", 100, f"个股维表同步完成,{result.get('instruments_rows', 0)} 只标的")
        return result

    scheduler.add_job(
        lambda: _run_tracked(_instruments_task, "instruments_sync"),
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=inst_sched["hour"], minute=inst_sched["minute"],
                            timezone="Asia/Shanghai"),
        id="pre_market_instruments",


        name="_instruments_job",
        misfire_grace_time=1800,
        replace_existing=True,
    )

    # 盘后: 日 K + enriched（时间由偏好决定）
    def _pipeline_then_refresh(on_progress=None):


        result = run_now(repo, capset, on_progress=on_progress)
        repo.refresh_cache()
        return result

    _retry_tries: dict = {}

    def _day_ready_or_retry(fn, job_id: str, *, max_tries: int, delay_min: int) -> bool:
        return _g.ready_or_retry(scheduler, repo, fn, job_id, _retry_tries,
                                 max_tries=max_tries, delay_min=delay_min)

    def _scheduled_pipeline():
        _run_tracked(_pipeline_then_refresh, "daily_pipeline")

        _day_ready_or_retry(_scheduled_pipeline, "daily_pipeline_retry", max_tries=4, delay_min=20)

    scheduler.add_job(
        _scheduled_pipeline,
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=sched["hour"], minute=sched["minute"],
                            timezone="Asia/Shanghai"),
        id="daily_pipeline",
        name="_pipeline_job",      # 同上: lambda 包裹会丢名字, 显式给中文映射用
        misfire_grace_time=3600,
        replace_existing=True,
    )


    def _qt_data_sync():
        from datetime import date, timedelta

        from app.services import lhb_sync

        try:
            end = date.today().isoformat()
            start = (date.today() - timedelta(days=7)).isoformat()
            n = lhb_sync.sync_lhb(repo.store.data_dir, start, end)
            logger.info("qt 龙虎榜同步: %s 行", n)
        except Exception as e:
            logger.warning("qt 龙虎榜同步失败: %s", e)

    scheduler.add_job(
        _qt_data_sync,

        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=35,
                            timezone="Asia/Shanghai"),
        id="qt_data_sync",
        misfire_grace_time=7200,
        replace_existing=True,
    )


    def _qt_news_sync():
        from app.services import news_sync

        try:
            n = news_sync.sync_news(repo.store.data_dir)
            logger.info("qt 新闻同步: 累计 %s 条", n)
        except Exception as e:
            logger.warning("qt 新闻同步失败: %s", e)


    scheduler.add_job(
        _qt_news_sync,
        trigger=CronTrigger(day_of_week="*", hour=16, minute=35,
                            timezone="Asia/Shanghai"),
        id="qt_news_sync",
        misfire_grace_time=7200,
        replace_existing=True,
    )


    def _qt_run_listed_models():
        from app.services.model_runner import run_all_listed
        from app.services.price_lookup import last_close_prices_strict
        from app.services.quant_models import ModelStore

        # 结算/估值吃当天日K收盘价: 当天日K没准备好就不跑(否则缺行的持仓按前一日价格成交), 有限次重试
        if not _day_ready_or_retry(_qt_run_listed_models, "qt_run_listed_models_retry",
                                   max_tries=12, delay_min=10):
            return

        state = _get_app_state()
        strategy_engine = getattr(state, "strategy_engine", None) if state else None
        if strategy_engine is None:
            ops_notify.alarm("model_run", "模型运行已跳过", "策略引擎未就绪, 今天没有运行上架模型", data_dir=repo.store.data_dir)
            return

        try:
            result = run_all_listed(
                data_dir=repo.store.data_dir,
                store=ModelStore(repo.store.data_dir),
                strategy_engine=strategy_engine,
                last_prices_fn=lambda codes: last_close_prices_strict(repo, codes),   # 查询失败抛异常→整轮中止
                depth_service=getattr(state, "depth_service", None),
            )
            if result.get("aborted"):
                # 计数与"日K未就绪"那 12 次分开(独立 job id), 中止时没有任何模型运行过, 重跑不会重复下单
                _g.retry_aborted(scheduler, _qt_run_listed_models, "qt_run_listed_models_price_retry",
                                 _retry_tries, result["aborted"], give_up=("model_run", "今日未卖出/未运行上架模型"),
                                 max_tries=12, delay_min=10, data_dir=repo.store.data_dir)
                return
            logger.info("qt 模型运行: %s 个上架模型已运行", result.get("ran", 0))
            # 两步上架制: 试运行(running)满3个交割日 → 自动正式上架
            from app.services.model_runner import auto_promote_running
            promoted = auto_promote_running(ModelStore(repo.store.data_dir), repo.store.data_dir)
            if promoted:
                logger.info("两步上架: %d 个试运行模型自动转正 %s", len(promoted), promoted)
        except Exception as e:
            ops_notify.alarm("model_run", "模型运行失败", e, data_dir=repo.store.data_dir)

    scheduler.add_job(
        _qt_run_listed_models,

        trigger=CronTrigger(day_of_week="mon-fri", hour=17, minute=25,
                            timezone="Asia/Shanghai"),
        id="qt_run_listed_models",
        misfire_grace_time=7200,
        replace_existing=True,
    )


    _backlog_flag = {"running": False}

    def _news_backlog_job():
        from app.services.trade_calendar import cn_now
        now = cn_now()


        if _backlog_flag["running"]:
            return


        from app.config import settings as _st
        from app.services.news_ai import backlog_should_defer
        from app.services.trade_calendar import is_trading_day
        defer, why = backlog_should_defer(
            now, trading_day=is_trading_day(now.date(), data_dir=repo.store.data_dir),
            peak_spec=str(getattr(_st, "ai_peak_windows", "") or ""))
        if defer:
            logger.debug("新闻自动补跑让路: %s", why)
            return
        _backlog_flag["running"] = True
        try:
            from app.services.news_ai import run_backlog_analysis
            pending, added = run_backlog_analysis(repo.store.data_dir, max_batches=3,
                                                  since_hours=48)
            if added:
                logger.info("新闻自动补跑: 近48h余量%d, 本轮补%d", pending, added)
        except Exception as e:
            logger.warning("新闻自动补跑失败: %s", e)
        finally:
            _backlog_flag["running"] = False

    # 每 15 分钟一轮(原为每小时15分)。没有未分析的新闻时 run_backlog_analysis 直接返回、
    # 不会调用 AI, 所以提频不增加费用, 只是把"最长等 1 小时"缩短到"最长等 15 分钟"。
    scheduler.add_job(
        _news_backlog_job,
        trigger=CronTrigger(minute="*/15", timezone="Asia/Shanghai"),
        id="news_backlog_hourly",
        misfire_grace_time=600,
        replace_existing=True,
    )


    depth_sched = preferences.get_depth_finalize_time()

    def _depth_finalize():
        depth_svc = getattr(_get_app_state(), "depth_service", None) if _get_app_state() else None
        if depth_svc:
            depth_svc.finalize()

    scheduler.add_job(
        _depth_finalize,
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=depth_sched["hour"], minute=depth_sched["minute"],
                            timezone="Asia/Shanghai"),
        id="depth_finalize",
        misfire_grace_time=3600,
        replace_existing=True,
    )

    def _refresh_kc50(prov) -> None:

        import json as _json
        from datetime import datetime as _dtn
        try:


            sec_code = "000688"
            if hasattr(prov, "get_sector_tree"):
                for sec in (prov.get_sector_tree() or []):
                    nm = str(sec.get("mc") or sec.get("name") or "")
                    if "科创50" in nm:
                        sec_code = str(sec.get("dm") or sec.get("code") or sec_code)
                        logger.info("kc50板块代码自发现: %s(%s)", sec_code, nm)
                        break
            members = prov.get_sector_members(sec_code) if hasattr(prov, "get_sector_members") else []
            codes = sorted({str(m.get("dm") or m.get("code") or "")[-6:]
                            for m in members if (m.get("dm") or m.get("code"))})
            codes = [c for c in codes if c.startswith("68")]
            if len(codes) >= 30:                      # 科创50应~50只, <30视为接口异常不覆盖
                p = repo.store.data_dir / "kc50_constituents.json"
                tmp = p.with_suffix(".json.tmp")
                tmp.write_text(_json.dumps({"codes": codes, "as_of": str(_dtn.now().date())},
                                           ensure_ascii=False), encoding="utf-8")
                tmp.replace(p)
                logger.info("kc50成分已刷新: %d 只", len(codes))
            else:
                logger.warning("kc50成分拉取异常(%d只), 保留旧文件", len(codes))
        except Exception as e:
            logger.warning("kc50成分刷新失败(保留旧文件): %s", e)

    # 仅本地显式配置的适配器可以注册模型调度任务。
    from app.services.nn_resolver import private_models_enabled, private_model_component
    if private_models_enabled():
        component = private_model_component("bar_nn_server")
        register_jobs = getattr(component, "register_jobs", None)
        if register_jobs is not None:
            register_jobs(scheduler, repo, _refresh_kc50)

    async def _market_snapshot_persist_job():
        '收盘后落盘全市场快照'
        import asyncio

        from app.services.market_snapshot import persist_closing_snapshot
        from app.services.trade_calendar import is_trading_day
        if not is_trading_day(data_dir=repo.store.data_dir):
            return
        try:
            r = await asyncio.to_thread(persist_closing_snapshot)
            logger.info("收盘快照落盘: %s", r)
        except Exception as e:
            logger.warning("收盘快照落盘任务异常: %s", str(e)[:120])

    scheduler.add_job(
        _market_snapshot_persist_job,

        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=5,
                            timezone="Asia/Shanghai"),
        id="market_snapshot_persist", misfire_grace_time=1800, replace_existing=True,
    )

    async def _equity_snapshot_job():
        '收盘后为每个模型账户落一条**逐日盯市权益**'
        import asyncio

        from app.services.equity_snapshot import snapshot_all_models
        from app.services.quant_models import ModelStore
        from app.services.trade_calendar import is_trading_day
        dd = repo.store.data_dir
        if not is_trading_day(data_dir=dd):
            return                       # 非交易日没有新权益点, 落了反而制造假台阶
        # 当天日K没准备好时取价会落回旧价/成本价, 而权益曲线是 append-only 的, 脏点永远留着 —— 宁可晚点写
        if not await asyncio.to_thread(_day_ready_or_retry, _equity_snapshot_job,
                                       "equity_snapshot_retry", max_tries=12, delay_min=10):
            return

        def _run():
            store = ModelStore(str(dd))
            codes: set[str] = set()
            import json as _json
            from pathlib import Path as _P
            for m in store.list():
                p = _P(dd) / "paper" / f"model_{m.id}.json"
                if not p.exists():
                    continue
                try:
                    codes.update((_json.loads(p.read_text(encoding="utf-8"))
                                  .get("positions") or {}).keys())
                except Exception:
                    continue
            from app.services.price_lookup import last_close_prices
            lp = last_close_prices(repo, sorted(codes)) if codes else {}
            return snapshot_all_models(dd, store, lp)

        try:
            n = await asyncio.to_thread(_run)
            logger.info("每日权益快照: 写入%d 跳过%d 失败%d",
                        n["written"], n["skipped"], n["errors"])
        except Exception as e:
            logger.warning("每日权益快照任务异常(不影响交易): %s", str(e)[:120])

    scheduler.add_job(
        _equity_snapshot_job,


        trigger=CronTrigger(day_of_week="mon-fri", hour=17, minute=20,
                            timezone="Asia/Shanghai"),
        id="equity_snapshot", misfire_grace_time=3000, replace_existing=True,
    )

    async def _control_consistency_job():
        """控制面双写一致性巡检(方案B第2步): 盘后检查文件真源vs影子库并记录连续通过天数。

        顺带做休市表体检 —— 这是每天必跑的盘后位置, 适合放"手工维护的东西该续了"的提醒。
        """
        import asyncio

        from app.services.control_store import daily_check
        from app.services.trade_calendar import coverage_warning, is_trading_day
        dd = repo.store.data_dir

        # 休市表缺失提醒: 手工维护的常量, 到期不补会**静默**把休市日当交易日跑
        warn = coverage_warning(dd)
        if warn:
            logger.warning("交易日历告警: %s", warn)


        if not is_trading_day(data_dir=dd):
            logger.info("控制面一致性巡检: 非交易日, 跳过(不计入连续交易日)")
            return

        res = await asyncio.to_thread(daily_check, dd)
        logger.info("控制面一致性巡检: 通过=%s 连续%d个交易日 %s",
                    res.get("all_match"), res.get("streak", 0),
                    ("不一致项: " + ",".join(res.get("mismatch", [])[:5]))
                    if not res.get("all_match") else "")

    scheduler.add_job(
        _control_consistency_job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=50,
                            timezone="Asia/Shanghai"),
        id="control_consistency", misfire_grace_time=3600, replace_existing=True,
    )


    review_sched = preferences.get_review_schedule()
    if review_sched["enabled"]:
        _register_review_job(scheduler, repo, review_sched["hour"], review_sched["minute"])
        logger.info("定时复盘已启用 @%02d:%02d 周一至周五",
                    review_sched["hour"], review_sched["minute"])

    scheduler.start()
    logger.info("调度器已启动; 维表@%02d:%02d, 管道@%02d:%02d, 盘口定版@%02d:%02d 周一至周五",
                inst_sched["hour"], inst_sched["minute"], sched["hour"], sched["minute"],
                depth_sched["hour"], depth_sched["minute"])
    # 盘中实时信号(MASTER_PLAN七): 交易时段每3分钟 拉快讯→AI→三因子→信号落地
    async def _intraday_signal_job():
        from app.services.intraday_signal import in_trading_window, poll_once
        if not in_trading_window():
            return
        try:
            r = await poll_once(_get_app_state(), repo.store.data_dir)
            if r.get("signals"):
                logger.info("盘中信号轮询: %s", r)
        except Exception as e:
            logger.warning("盘中信号任务失败: %s", e)

    if private_models_enabled():
        scheduler.add_job(_intraday_signal_job, "cron",
                      day_of_week="mon-fri", hour="9-14", minute="*/3",
                      id="intraday_signal", replace_existing=True)

    return scheduler


# app_state 延迟引用(start_scheduler 在 lifespan 早期调用, app.state 可能还没就绪)
_app_state_ref = None


def set_app_state(app_state) -> None:
    """lifespan 注册 app.state 引用, 供 scheduled job 访问 depth_service 等单例。"""
    global _app_state_ref
    _app_state_ref = app_state


def _get_app_state():
    return _app_state_ref
