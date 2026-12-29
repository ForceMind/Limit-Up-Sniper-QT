'指数 / ETF 数据同步服务'
from __future__ import annotations

import gc
import logging
import math
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from app.datacore.capabilities import Cap, CapabilitySet
from app.datacore.client import get_client
from app.datacore.repository import KlineRepository
from app.indicators.pipeline import compute_enriched
from app.services import kline_sync, preferences

logger = logging.getLogger(__name__)

# exchanges.get_instruments 查询的交易所(沪深京)
_EXCHANGES = ["SH", "SZ", "BJ"]


def _quotes_to_index_instruments(resp) -> pl.DataFrame:
    '将旧上游 quotes 响应规范为指数 instruments(已停用)'
    if resp is None:
        return pl.DataFrame()

    if isinstance(resp, pl.DataFrame):
        df = resp
    elif hasattr(resp, "columns"):
        df = pl.from_pandas(resp.reset_index() if hasattr(resp, "reset_index") else resp)
    else:
        rows: list[dict] = []
        for q in resp or []:
            item = q if isinstance(q, dict) else {}
            ext = item.get("ext") or {}
            symbol = item.get("symbol")
            if not symbol:
                continue
            rows.append({
                "symbol": str(symbol),
                "name": ext.get("name") or item.get("name") or str(symbol),
            })
        df = pl.DataFrame(rows)

    if df.is_empty() or "symbol" not in df.columns:
        return pl.DataFrame()

    rename = {"ts_code": "symbol"}
    df = df.rename({k: v for k, v in rename.items() if k in df.columns})

    if "name" not in df.columns:
        if "ext" in df.columns:
            df = df.with_columns(pl.col("symbol").cast(pl.Utf8).alias("name"))
        else:
            df = df.with_columns(pl.col("symbol").cast(pl.Utf8).alias("name"))

    result = df.select([
        pl.col("symbol").cast(pl.Utf8),
        pl.col("name").cast(pl.Utf8),
    ]).with_columns([
        pl.col("symbol").str.split(".").list.first().alias("code"),
        pl.lit("index").alias("asset_type"),
    ])
    return result.unique(subset=["symbol"], keep="last").sort("symbol")


def _fetch_instruments_by_type(instrument_type: str, asset_type_label: str) -> pl.DataFrame:
    '用免费的 exchanges.get_instruments 拉取指定类型的标的列表'
    tf = get_client()
    rows: list[dict] = []
    for ex in _EXCHANGES:
        try:
            items = tf.exchanges.get_instruments(ex, instrument_type=instrument_type)
            for it in items or []:
                item = it if isinstance(it, dict) else {}
                symbol = item.get("symbol")
                if not symbol:
                    continue
                rows.append({
                    "symbol": str(symbol),
                    "name": item.get("name") or str(symbol),
                })
        except Exception as e:
            logger.warning("get_instruments(%s, type=%s) 拉取失败: %s", ex, instrument_type, e)

    if not rows:
        return pl.DataFrame()

    return (
        pl.DataFrame(rows)
        .with_columns([
            pl.col("symbol").str.split(".").list.first().alias("code"),
            pl.lit(asset_type_label).alias("asset_type"),
        ])
        .unique(subset=["symbol"], keep="last")
        .sort("symbol")
    )


def sync_index_instruments(
    repo: KlineRepository,
    pull_index: bool = True,
    pull_etf: bool = True,
) -> int:
    '同步指数 / ETF 标的维表,返回标的总数'
    # 走数据源无关的 provider 中间层(默认 Biying)。指数 /hsindex/list, ETF /hjstock/etf/list。
    # 旧 _fetch_instruments_by_type + get_by_universes 依赖已移除的上游 SDK(get_client 抛错), 不再用。
    from app.config import settings as _settings
    from app.data_providers.registry import get_provider
    _prov = get_provider(getattr(_settings, "data_provider", "biying"))

    index_parts: list[pl.DataFrame] = []
    etf_parts: list[pl.DataFrame] = []

    if pull_index:
        try:
            index_df = _prov.get_index_instruments() if hasattr(_prov, "get_index_instruments") else pl.DataFrame()
        except Exception as e:
            logger.warning("指数 instruments 拉取失败: %s", e)
            index_df = pl.DataFrame()
        if index_df is not None and not index_df.is_empty():
            index_parts.append(index_df)
    if pull_etf:
        try:
            etf_df = _prov.get_instruments("etf")
        except Exception as e:
            logger.warning("ETF instruments 拉取失败: %s", e)
            etf_df = pl.DataFrame()
        if etf_df is not None and not etf_df.is_empty():
            etf_parts.append(etf_df)

    total = 0
    if index_parts:
        index_inst = pl.concat(index_parts, how="diagonal_relaxed").unique(subset=["symbol"], keep="last").sort("symbol")
        if not index_inst.is_empty():
            repo.save_index_instruments(index_inst)
            total += index_inst.height
    if etf_parts:
        etf_inst = pl.concat(etf_parts, how="diagonal_relaxed").unique(subset=["symbol"], keep="last").sort("symbol")
        if not etf_inst.is_empty():
            repo.save_etf_instruments(etf_inst)
            total += etf_inst.height

    if total == 0:
        logger.warning("指数/ETF 标的列表为空(pull_index=%s, pull_etf=%s)", pull_index, pull_etf)
        return 0
    repo.refresh_index_views()
    logger.info("指数/ETF 标的同步完成: %d 只", total)
    return total


def sync_etf_instruments(repo: KlineRepository) -> int:
    '单独同步 ETF 标的维表(返回 ETF 数量)'
    from app.config import settings
    from app.data_providers.registry import get_provider

    provider = get_provider(getattr(settings, "data_provider", "biying"))
    try:
        etf_df = provider.get_instruments("etf")
    except Exception as e:
        logger.warning("ETF instruments 拉取失败: %s", e)
        return 0
    if etf_df is None or etf_df.is_empty():
        return 0
    repo.save_etf_instruments(etf_df)
    repo.refresh_index_views()
    return etf_df.height


def sync_and_persist_index_daily(
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    symbols_override: list[str] | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    '同步指数/ETF 日K到独立 parquet,并计算 enriched'
    if not capset.has(Cap.KLINE_DAILY_BATCH):
        return 0

    if symbols_override:
        symbols = sorted(set(s for s in symbols_override if s))
        if not symbols:
            return 0
    else:
        instruments = repo.get_index_instruments()
        if instruments.is_empty():
            sync_index_instruments(repo, pull_index=True, pull_etf=False)
            instruments = repo.get_index_instruments()
        if not instruments.is_empty() and "asset_type" in instruments.columns:
            instruments = instruments.filter(pl.col("asset_type") != "etf")
        if instruments.is_empty() or "symbol" not in instruments.columns:
            return 0
        symbols = sorted(set(instruments["symbol"].to_list()))
    lim = capset.limits(Cap.KLINE_DAILY_BATCH)
    batch_size = preferences.get_index_daily_batch_size()
    if lim and lim.batch:
        batch_size = min(batch_size, lim.batch)
    rpm = lim.rpm if lim else None

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    total_rows = 0
    interval = (60.0 / rpm) if rpm else 0
    chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]
    for i, chunk in enumerate(chunks):
        if i > 0 and interval > 0 and len(chunks) > rpm:
            import time
            time.sleep(interval)
        raw = kline_sync.sync_daily_batch(
            chunk,
            count=count,
            batch_size=None,
            start_time=start_time,
            end_time=end_time,
            asset_type="index",
        )
        if raw.is_empty():
            continue

        repo.append_index_daily(raw)
        enriched = compute_enriched(raw, factors=None, instruments=None)
        repo.append_index_enriched(enriched)
        total_rows += raw.height
        logger.info("指数/ETF 日K同步: 批次 %d/%d, 新增 %d 行", i + 1, len(chunks), raw.height)
        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))
        del raw, enriched
        gc.collect()
    repo.refresh_index_views()
    return total_rows


def _load_etf_factors(repo: KlineRepository) -> pl.DataFrame:
    factor_path = repo.store.data_dir / "adj_factor_etf" / "all.parquet"
    if not factor_path.exists():
        return pl.DataFrame()
    try:
        return pl.read_parquet(factor_path)
    except Exception as e:
        logger.warning("ETF 复权因子读取失败: %s", e)
        return pl.DataFrame()


def sync_etf_adj_factor(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    on_chunk_done=None,
) -> tuple[int, list[str]]:
    """同步 ETF 复权因子；失败由调用方降级为 warning。"""
    return kline_sync.sync_adj_factor(
        symbols,
        repo,
        capset,
        start_time=start_time,
        end_time=end_time,
        on_chunk_done=on_chunk_done,
        asset_type="etf",
    )


def sync_and_persist_etf_daily(
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    symbols_override: list[str] | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    """同步 ETF 日K到独立 kline_etf_* parquet,并计算 ETF enriched。
    on_chunk_done(current, total) 每个批次完成后回调。
    """
    if not capset.has(Cap.KLINE_DAILY_BATCH):
        return 0

    if symbols_override:
        symbols = sorted(set(s for s in symbols_override if s))
    else:
        instruments = repo.get_etf_instruments()
        if instruments.is_empty():
            sync_etf_instruments(repo)
            instruments = repo.get_etf_instruments()
        if instruments.is_empty() or "symbol" not in instruments.columns:
            return 0
        symbols = sorted(set(instruments["symbol"].to_list()))
    if not symbols:
        return 0

    lim = capset.limits(Cap.KLINE_DAILY_BATCH)
    batch_size = preferences.get_index_daily_batch_size()
    if lim and lim.batch:
        batch_size = min(batch_size, lim.batch)
    rpm = lim.rpm if lim else None

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    total_rows = 0
    interval = (60.0 / rpm) if rpm else 0
    chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]
    factors = _load_etf_factors(repo)
    for i, chunk in enumerate(chunks):
        if i > 0 and interval > 0 and len(chunks) > rpm:
            import time
            time.sleep(interval)
        raw = kline_sync.sync_daily_batch(
            chunk,
            count=count,
            batch_size=None,
            start_time=start_time,
            end_time=end_time,
            asset_type="etf",
        )
        if raw.is_empty():
            continue

        repo.append_etf_daily(raw)
        batch_factors = factors.filter(pl.col("symbol").is_in(chunk)) if not factors.is_empty() else factors
        # ETF 使用复权和通用技术指标；不传 instruments，避免套用 A股涨跌停/连板逻辑。
        enriched = compute_enriched(raw, factors=batch_factors, instruments=None)
        repo.append_etf_enriched(enriched)
        total_rows += raw.height
        logger.info("ETF 日K同步: 批次 %d/%d, 新增 %d 行", i + 1, len(chunks), raw.height)
        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))
        del raw, enriched
        gc.collect()
    repo.refresh_index_views()
    return total_rows


CORE_INDICES = [
    "000001.SH", "399001.SZ", "399006.SZ", "000680.SH", "000688.SH",
    "000300.SH", "000905.SH", "000016.SH", "000852.SH",
]


_MIN_INDEX_COVERAGE_RATIO = 0.5


_MIN_HISTORY_RETENTION_RATIO = 0.9

#: 同步模式。auto = 表里已有历史就增量合并, 空表(首次建表)才全量重建。
_SYNC_MODES = ("auto", "merge", "rebuild")


class IndexHistoryTruncation(RuntimeError):
    """整表替换会抹掉大段历史 —— 全量重建被历史保全闸拒绝。

    调用方可以捕获它降级为增量合并(见 sync_core_index_daily_biying), 但**绝不能吞掉
    继续做替换**: 抛出时旧数据一行都还没动。
    """


def _index_table_dates(data_dir: Path, table: str) -> set[str]:
    """某张指数表当前落盘的日期分区集合(只认真有 parquet 的分区)。"""
    base = data_dir / table
    if not base.exists():
        return set()
    return {
        d.name[len("date="):]
        for d in base.glob("date=*")
        if d.is_dir() and any(d.glob("*.parquet"))
    }


def _frame_dates(df: pl.DataFrame) -> set[str]:
    """DataFrame 里的日期集合, 归一成与分区目录名同一种 'YYYY-MM-DD' 字符串。"""
    if df.is_empty() or "date" not in df.columns:
        return set()
    return {d.isoformat() if hasattr(d, "isoformat") else str(d) for d in df["date"].to_list()}


def _assert_history_retained(data_dir: Path, raw: pl.DataFrame) -> None:
    '全量重建前的**历史保全闸**: 新数据没盖住旧表绝大部分日期, 就不许整表替换'
    old = _index_table_dates(data_dir, "kline_index_daily") | _index_table_dates(
        data_dir, "kline_index_enriched")
    if not old:
        return
    kept = len(old & _frame_dates(raw))
    ratio = kept / len(old)
    if ratio < _MIN_HISTORY_RETENTION_RATIO:
        raise IndexHistoryTruncation(
            f"整表替换会丢历史: 本次数据只覆盖旧表 {kept}/{len(old)} 天"
            f"(留存率 {ratio:.1%} < {_MIN_HISTORY_RETENTION_RATIO:.0%}), 拒绝替换"
        )


def _drop_boundary_prev_close_holes(repo: KlineRepository, storage: pl.DataFrame) -> pl.DataFrame:
    '增量合并前, 丢掉"prev_close 算不出来、而表里已有正确值"的那几行'
    if storage.is_empty() or "prev_close" not in storage.columns:
        return storage
    holes = storage.filter(pl.col("prev_close").is_null())
    if holes.is_empty():
        return storage

    base = repo.store.data_dir / "kline_index_enriched"
    rows: list[dict] = []
    for ds in {str(d) for d in holes["date"].to_list()}:
        part = base / f"date={ds}" / "part.parquet"
        if not part.exists():
            continue
        try:
            old = pl.read_parquet(part)
        except Exception as e:
            logger.warning("指数 enriched 分区读取失败, 该日不做边界保护 %s: %s", part, e)
            continue
        if "symbol" not in old.columns:
            continue
        rows.extend({"symbol": str(s), "_ds": ds} for s in old["symbol"].to_list())
    if not rows:
        return storage

    existing = pl.DataFrame(rows).unique().with_columns(pl.lit(True).alias("_kept"))
    tagged = storage.with_columns(pl.col("date").cast(pl.Utf8).alias("_ds"))
    joined = tagged.join(existing, on=["symbol", "_ds"], how="left")
    dropped = joined.filter(pl.col("prev_close").is_null() & pl.col("_kept").fill_null(False))
    if dropped.height:
        logger.info("指数增量合并: %d 行窗口首日 enriched 因前收盘算不出且表内已有正确值, 不覆盖",
                    dropped.height)
    return joined.filter(
        ~(pl.col("prev_close").is_null() & pl.col("_kept").fill_null(False))
    ).select(storage.columns)


def _merge_index_tables(repo: KlineRepository, raw: pl.DataFrame, enriched: pl.DataFrame) -> None:
    '增量合并: 按 (symbol,date) upsert 进现有两张表, **不删除任何已有日期**'
    from app.indicators.pipeline import ENRICHED_STORAGE_COLS

    repo.append_index_daily(raw)
    storage = enriched.select([c for c in ENRICHED_STORAGE_COLS if c in enriched.columns])
    storage = _drop_boundary_prev_close_holes(repo, storage)
    if storage.is_empty():
        logger.warning("指数增量合并: enriched 无可写入行, 本次只更新了日K表")
    else:
        repo.append_index_enriched(storage)
    repo.refresh_index_views()


def clean_index_pollution(repo: KlineRepository) -> int:
    '清空指数日K/enriched(历史曾被撞码股票行污染)'
    import shutil
    removed = 0
    for sub in ("kline_index_daily", "kline_index_enriched"):
        base = repo.store.data_dir / sub
        if base.exists():
            removed += sum(1 for _ in base.rglob("*.parquet"))
            shutil.rmtree(base)
    repo.refresh_index_views()
    logger.info("指数表已清空重建准备: 删除 %d 个分区文件", removed)
    return removed


_BIYING_BASE = "https://api.biyingapi.com"


def _biying_lic() -> str:
    import os
    lic = os.getenv("BIYING_LICENSE", "").strip()
    if lic:
        return lic
    try:
        from app import secrets_store
        lic = str(secrets_store.load().get("biying_license") or "").strip()
        if lic:
            return lic
        from app.config import settings
        return (settings.biying_license or "").strip()
    except Exception:
        return ""


def _rebuild_index_tables_staged(repo: KlineRepository, raw: pl.DataFrame, enriched: pl.DataFrame) -> None:
    '把全量重取的指数日K/enriched 写入独立 staging 目录, 全部写完后**跨表原子**切换'
    import shutil

    from app.datacore.repository import _PARQUET_WRITE_LOCK, _atomic_write_parquet
    from app.indicators.pipeline import ENRICHED_STORAGE_COLS
    from app.services.atomic_io import atomic_swap_dirs

    data_dir = repo.store.data_dir
    _assert_history_retained(data_dir, raw)
    enriched_storage = enriched.select([c for c in ENRICHED_STORAGE_COLS if c in enriched.columns])
    specs: list[tuple[str, pl.DataFrame]] = [
        ("kline_index_daily", raw),
        ("kline_index_enriched", enriched_storage),
    ]

    staged_dirs: list[tuple[Path, Path]] = []
    with _PARQUET_WRITE_LOCK:  # 与 realtime flush / 盘后管道共享同一把 parquet 写锁, 序列化读改写
        try:
            for table, df in specs:
                if df.is_empty():
                    # raw 已在调用方校验非空+覆盖率达标; enriched 理论上可能因停牌过滤等
                    # 计算后变空(极端边界)。**整组放弃**, 两张表都保留旧数据: 只切一张
                    # 正是要防的"一新一旧", 用空表换掉旧表更是先删后拉的同一种坑。
                    raise ValueError(f"核心指数重建放弃: {table} 计算结果为空, 两张表均保留旧数据")
                base = data_dir / table
                staging = data_dir / f"{table}.staging"
                if staging.exists():
                    shutil.rmtree(staging)
                staging.mkdir(parents=True)
                for date_df in df.partition_by("date"):
                    dt = date_df["date"][0]
                    ds = dt.isoformat() if hasattr(dt, "isoformat") else str(dt)
                    out = staging / f"date={ds}" / "part.parquet"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    _atomic_write_parquet(date_df.sort(["symbol", "date"]), out)
                staged_dirs.append((base, staging))

            # staging 全部写完才开始切换; 跨表事务自己负责失败回滚与崩溃恢复,
            # 异常继续抛出——调用方(sync_core_index_daily_biying)不吞这个异常。
            atomic_swap_dirs(staged_dirs)
        except Exception:
            for _, staging in staged_dirs:
                shutil.rmtree(staging, ignore_errors=True)
            raise
    repo.refresh_index_views()


def sync_core_index_daily_biying(repo: KlineRepository, days: int = 400,
                                 mode: str = "auto") -> int:
    '核心指数日K同步(多源: 必盈 hsindex/history → 腾讯 fqkline 自动降级)'
    from app.services.index_sources import index_history

    if mode not in _SYNC_MODES:
        raise ValueError(f"未知的指数同步模式 {mode!r}, 可选: {_SYNC_MODES}")

    raw, src = index_history(CORE_INDICES, days=days)
    covered = raw["symbol"].n_unique() if not raw.is_empty() and "symbol" in raw.columns else 0
    # ceil 而不是 round: round(9*0.5) 是四舍五入到偶数(=4), 会悄悄把"整数一半"阈值降低半只;
    # ceil 保证"至少覆盖一半"是字面意思(9只→≥5只), 不被浮点/银行家舍入偷走语义。
    min_coverage = max(1, math.ceil(len(CORE_INDICES) * _MIN_INDEX_COVERAGE_RATIO))
    if raw.is_empty() or covered < min_coverage:
        logger.warning(
            "核心指数同步: 数据源覆盖不足(源=%s, 覆盖 %d/%d 只, 需要≥%d 只), 保留旧数据不清空",
            src, covered, len(CORE_INDICES), min_coverage,
        )
        return 0

    enriched = compute_enriched(raw, factors=None, instruments=None)
    data_dir = repo.store.data_dir
    has_history = bool(_index_table_dates(data_dir, "kline_index_daily")
                       or _index_table_dates(data_dir, "kline_index_enriched"))
    want_rebuild = mode == "rebuild" or (mode == "auto" and not has_history)

    if want_rebuild:
        try:
            _rebuild_index_tables_staged(repo, raw, enriched)
            logger.info("核心指数同步(%s, 全量重建): %d 行(%d 只指数)", src, raw.height, covered)
            return raw.height
        except IndexHistoryTruncation as e:
            # 降级必须带来源标记: 说清"本轮实际做的是合并, 不是你点的重建", 以及为什么。
            logger.warning("核心指数全量重建被历史保全闸拒绝, 本轮降级为增量合并: %s", e)

    _merge_index_tables(repo, raw, enriched)
    logger.info("核心指数同步(%s, 增量合并): %d 行(%d 只指数)", src, raw.height, covered)
    return raw.height
