'日 K 同步服务(§7.7 Step 1)'
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import polars as pl

from app.datacore.capabilities import Cap, CapabilitySet
from app.datacore.client import get_client
from app.datacore.repository import KlineRepository, _atomic_write_parquet
from app.indicators.pipeline import filter_halt_days

logger = logging.getLogger(__name__)


class PartialSyncError(RuntimeError):
    """同步部分完成(检查点已保留可续传)。上层任务应显示失败而非假装成功(评审P2-2)。

    partial: 已拉到的数据(日K路径), 调用方应先落盘再上抛, 不能整批丢弃。
    """

    def __init__(self, msg: str, partial=None, failed=None):
        super().__init__(msg)
        self.partial = partial
        self.failed = failed or []


# 标准列(无论 SDK 返回什么形状,我们把它规范成这套)
CANONICAL_DAILY_COLS = [
    "symbol", "date", "open", "high", "low", "close", "volume", "amount",
]


def _normalize_daily(df_in, default_symbol: str | None = None) -> pl.DataFrame:
    """把 SDK 返回的 pandas/任意 DataFrame 规范成 canonical 列。"""
    if df_in is None or len(df_in) == 0:
        return pl.DataFrame()

    if not isinstance(df_in, pl.DataFrame):
        df = pl.from_pandas(df_in.reset_index() if hasattr(df_in, "reset_index") else df_in)
    else:
        df = df_in

    # 兼容字段名差异
    rename_map = {
        "ts_code": "symbol",
        "trade_date": "date",
        "vol": "volume",
        "amt": "amount",
        "datetime": "date",
    }
    df = df.rename({k: v for k, v in rename_map.items() if k in df.columns})

    if "symbol" not in df.columns and default_symbol is not None:
        df = df.with_columns(pl.lit(default_symbol).alias("symbol"))

    # 类型规范
    if "date" in df.columns and df.schema["date"] != pl.Date:
        df = df.with_columns(pl.col("date").cast(pl.Date, strict=False))

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))
    for col in ("volume", "amount"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    # 过滤停牌日 (open/high 为 0; close 可能被填充为前收盘价, 不能用全零判断)
    df = filter_halt_days(df)

    # 只保留 canonical 列
    keep = [c for c in CANONICAL_DAILY_COLS if c in df.columns]
    return df.select(keep)


def sync_daily_batch(symbols: list[str],
                     count: int | None = None,
                     batch_size: int | None = None,
                     rpm: int | None = None,
                     start_time: datetime | None = None,
                     end_time: datetime | None = None,
                     on_chunk_done: Callable[[int, int], None] | None = None,
                     asset_type: str = "stock",
                     retry_rounds: int = 0,
                     known_inactive: set[str] | None = None,
                     new_listing: Callable[[list[str]], set[str]] | None = None) -> pl.DataFrame:
    '批量拉取多股日 K'
    # 走数据源无关的 provider 抽象(默认 Biying, 见 config.data_provider)。
    from app.config import settings
    from app.data_providers.registry import get_provider
    from app.services import daily_sync_guard as _g
    provider = get_provider(getattr(settings, "data_provider", "biying"))
    out: list[pl.DataFrame] = []
    interval = (60.0 / rpm) if rpm else 0

    if batch_size is None:
        chunks = [symbols]
    else:
        chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]

    failed_syms: list[str] = []
    for i, chunk in enumerate(chunks):
        if i > 0 and interval > 0 and len(chunks) > rpm:
            time.sleep(interval)
        # 批整体异常 / 批内单标失败都记入 failed_syms, 不静默跳过(旧版只 continue, 昨天失败的
        # 股票永远不会被重拉 = 永久数据空洞); 实现见 daily_sync_guard.fetch_chunk
        df_chunk, chunk_failed = _g.fetch_chunk(provider, chunk, start_time, end_time, asset_type)
        if df_chunk is not None and not df_chunk.is_empty():
            out.append(df_chunk)
        failed_syms.extend(chunk_failed)

        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))

    if failed_syms and new_listing:   # 本地从没有过日K行且请求失败 = 疑似尚未上市(必盈对其回 503): 不重试(会反复顶开熔断器)、不算失败
        pending = new_listing(failed_syms)
        if pending:
            logger.info("日K: %d 只无任何历史且请求失败, 视为尚未上市, 不重试: %s", len(pending), ", ".join(sorted(pending)[:10]))
            failed_syms = [s for s in failed_syms if s not in pending]
    if failed_syms and retry_rounds:
        extra, failed_syms = _g.retry_failed(provider, failed_syms, start_time, end_time, asset_type,
                                             batch_size or len(symbols), rounds=retry_rounds)
        out.extend(extra)
    if failed_syms and known_inactive:
        failed_syms, _ = _g.split_inactive(failed_syms, known_inactive)
    if failed_syms:
        got = pl.concat(out, how="diagonal_relaxed") if out else pl.DataFrame()
        preview = ", ".join(failed_syms[:20])
        more = f" 等{len(failed_syms)}只" if len(failed_syms) > 20 else ""
        raise PartialSyncError(
            f"日K部分完成: 已拉 {got.height} 行, {len(failed_syms)}/{len(symbols)} 只失败"
            f"(失败标的: {preview}{more}; 不会被自动补齐, 需按同一区间重跑)",
            partial=got, failed=failed_syms)
    if not out:
        return pl.DataFrame()
    return pl.concat(out, how="diagonal_relaxed")


def sync_and_persist_daily_batch(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    """批量同步日 K 并落到 Parquet。返回写入的行数。

    start_date/end_date: 外部传入的时间范围(由 pipeline 根据已有数据计算)。
    未传入时默认拉最近 1 年。
    """
    if not symbols or not capset.has(Cap.KLINE_DAILY_BATCH):
        return 0

    lim = capset.limits(Cap.KLINE_DAILY_BATCH)
    batch_size = lim.batch if lim and lim.batch else 100
    rpm = lim.rpm if lim else None

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    from app.services import daily_sync_guard as _g
    bulk = len(symbols) > _g.BULK_MIN_SYMBOLS   # 单只/小批手动调用保持严格
    if bulk:   # 先补上次被容忍的缺口(增量起点是全局最新日, 不单独补就永远缺)
        from app.config import settings
        from app.data_providers.registry import get_provider
        _g.heal_gaps(repo, get_provider(getattr(settings, "data_provider", "biying")), batch_size, end_time)
    err: PartialSyncError | None = None


    inactive = _g.inactive_symbols(symbols, repo) if bulk else set()
    try:
        df = sync_daily_batch(
            [s for s in symbols if s not in inactive], count=count, batch_size=batch_size, rpm=rpm,
            start_time=start_time, end_time=end_time,
            on_chunk_done=on_chunk_done,
            retry_rounds=_g.RETRY_ROUNDS if bulk else 0,
            known_inactive=inactive or None,
            new_listing=(lambda ss: _g.note_pending(repo, ss)) if bulk else None,
        )
    except PartialSyncError as e:

        if e.partial is None or e.partial.is_empty():
            raise
        df, err = e.partial, e

    if df.is_empty():
        return 0

    repo.append_daily(df)

    try:
        d = repo.store.data_dir.as_posix()
        repo.register_parquet_view("kline_daily", f"{d}/kline_daily/**/*.parquet")
    except Exception as e:
        logger.warning("刷新 kline_daily 视图失败: %s", e)

    if err is not None:
        if bulk:   # 无论容忍还是上抛, 已落盘后增量起点都会前移, 失败标的不记就永远补不上
            _g.record_gaps(repo.store.data_dir, err.failed, start_time.date())
        if bulk and len(err.failed) <= max(10, len(symbols) * _g.MAX_TOLERATED_FAIL_FRAC):
            # 极少数在市标的重试后仍失败: 已落盘的照常往下走(否则 enriched 又停产), 下次同步先补缺口表
            logger.warning("日K 缺口(在市标的重试后仍失败, 已记入缺口表待补): %s", err.failed)
        else:
            raise err
    return df.height


def sync_daily_by_quotes(repo: KlineRepository) -> int:
    """用实时行情接口拉全市场当日数据,覆写 kline_daily 今天分区。

    一个请求覆盖 ~5500 只股票,比 batch K-line 快几个数量级。
    返回写入的行数。
    """
    from datetime import date as _date

    from app.datacore.client import get_client

    tf = get_client()
    try:
        resp = tf.quotes.get_by_universes(universes=["CN_Equity_A"])
    except Exception as e:
        logger.warning("get_by_universes 拉取失败: %s", e)
        return 0

    if not resp:
        logger.warning("get_by_universes 返回为空")
        return 0

    records = []
    for q in resp:
        ext = q.get("ext") or {}
        # prev_close(交易所除权调整后前收盘): 必须持久化到 daily, 否则盘后/全量 pipeline
        # 缺它 → 退回 close.shift(1) → 除权日假暴涨跌。多字段名兜底, 取不到则 None(不劣化)。
        prev_close = (q.get("prev_close") or q.get("pre_close")
                      or ext.get("prev_close") or ext.get("pre_close"))
        records.append({
            "symbol": q.get("symbol"),
            "open": q.get("open"),
            "high": q.get("high"),
            "low": q.get("low"),
            "close": q.get("last_price"),
            "volume": q.get("volume"),
            "amount": q.get("amount"),
            "prev_close": prev_close,
        })

    df = pl.DataFrame(records)
    if df.is_empty():
        return 0

    today = _date.today()
    daily_df = df.with_columns(pl.lit(today).cast(pl.Date).alias("date"))

    # 过滤停牌 (open/high 为 0; close 可能被填充为前收盘价, 不能用全零判断)
    daily_df = filter_halt_days(daily_df)

    repo.flush_live_daily(daily_df)
    logger.info("sync_daily_by_quotes: 已覆写 %d 只标的当日日K (%s)", daily_df.height, today)
    return daily_df.height


def _normalize_adj_factor(raw) -> pl.DataFrame:
    """Normalize SDK ex_factors response to symbol/trade_date/ex_factor."""
    if raw is None or len(raw) == 0:
        return pl.DataFrame()
    if isinstance(raw, dict):
        rows: list[dict] = []
        for sym, values in raw.items():
            for item in values or []:
                row = dict(item or {})
                row.setdefault("symbol", sym)
                rows.append(row)
        df = pl.DataFrame(rows) if rows else pl.DataFrame()
    elif isinstance(raw, pl.DataFrame):
        df = raw
    else:
        df = pl.from_pandas(raw.reset_index() if hasattr(raw, "reset_index") else raw)
    if df.is_empty():
        return df
    # rename: timestamp/date → trade_date, adj_factor → ex_factor
    # 注意: 新版 SDK 可能同时返回 timestamp 和 trade_date (或 adj_factor 和 ex_factor),
    # 直接 rename 会产生重复列报错。仅当目标列不存在时才 rename。
    rename_map: dict[str, str] = {}
    for src, dst in (("timestamp", "trade_date"), ("date", "trade_date"), ("adj_factor", "ex_factor")):
        if src in df.columns and dst not in df.columns:
            rename_map[src] = dst
    df = df.rename(rename_map)
    if "trade_date" in df.columns:
        if df.schema["trade_date"] in {pl.Int64, pl.Int32, pl.UInt64, pl.UInt32, pl.Float64, pl.Float32}:
            df = df.with_columns(
                pl.from_epoch(pl.col("trade_date").cast(pl.Int64), time_unit="ms").dt.date().alias("trade_date")
            )
        else:
            df = df.with_columns(pl.col("trade_date").cast(pl.Date, strict=False))
    if "ex_factor" in df.columns:
        df = df.with_columns(pl.col("ex_factor").cast(pl.Float64, strict=False))
    cols = [c for c in ["symbol", "trade_date", "ex_factor"] if c in df.columns]
    if len(cols) < 3:
        return pl.DataFrame()
    return df.select(cols).drop_nulls()


def sync_adj_factor(symbols: list[str], repo: KlineRepository,
                    capset: CapabilitySet,
                    start_time: datetime | None = None,
                    end_time: datetime | None = None,
                    on_chunk_done: Callable[[int, int], None] | None = None,
                    asset_type: str = "stock") -> tuple[int, list[str]]:
    '同步除权因子(Starter+)'
    if not capset.has(Cap.ADJ_FACTOR) or not symbols:
        return 0, []

    tf = get_client()
    lim = capset.limits(Cap.ADJ_FACTOR)
    batch_size = lim.batch if lim and lim.batch else 50
    rpm = lim.rpm if lim else 30
    interval = 60.0 / rpm if rpm else 0

    # 构建 SDK 参数
    sdk_kwargs: dict = {"as_dataframe": True, "batch_size": batch_size, "show_progress": False}
    if start_time:
        sdk_kwargs["start_time"] = _datetime_to_ms(start_time)
    if end_time:
        sdk_kwargs["end_time"] = _datetime_to_ms(end_time)

    chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]
    all_dfs: list[pl.DataFrame] = []

    for i, chunk in enumerate(chunks):
        if i > 0 and interval > 0 and len(chunks) > rpm:
            time.sleep(interval)
        try:
            raw = tf.klines.ex_factors(chunk, **sdk_kwargs)
            normalized = _normalize_adj_factor(raw)
            if not normalized.is_empty():
                all_dfs.append(normalized)
            logger.debug("adj_factor 批次 %d/%d: %d 只", i + 1, len(chunks), len(chunk))
        except Exception as e:
            logger.warning("adj_factor 批次 %d 拉取失败: %s", i + 1, e)

        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))

    if not all_dfs:
        return 0, []

    new_data = pl.concat(all_dfs, how="diagonal_relaxed") if len(all_dfs) > 1 else all_dfs[0]

    # 提取受影响的 symbol 列表(合并前)
    affected = new_data["symbol"].unique().to_list()

    factor_dir = "adj_factor_etf" if asset_type == "etf" else "adj_factor"
    out = repo.store.data_dir / factor_dir / "all.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)

    if out.exists():
        existing = pl.read_parquet(out)
        before = existing.height
        merged = pl.concat([existing, new_data]).unique(
            subset=["symbol", "trade_date"], keep="last",
        ).sort(["symbol", "trade_date"])
        _atomic_write_parquet(merged, out)
        added = merged.height - before
        logger.info("adj_factor 合并完成: 共 %d 行(新增 %d), 本次拉取 %d 行/%d 只",
                     merged.height, added, new_data.height, len(symbols))
        return added, affected
    else:
        _atomic_write_parquet(new_data.sort(["symbol", "trade_date"]), out)
        logger.info("adj_factor 同步完成: %d 行(%d 只)", new_data.height, len(symbols))
        return new_data.height, affected


# ===== 分钟 K 同步 =====

CANONICAL_MINUTE_COLS = [
    "symbol", "datetime", "open", "high", "low", "close", "volume", "amount",
]


def _normalize_minute(df_in, default_symbol: str | None = None) -> pl.DataFrame:
    """把 SDK 返回的分钟 K 数据规范成 canonical 列。"""
    if df_in is None or len(df_in) == 0:
        return pl.DataFrame()

    if not isinstance(df_in, pl.DataFrame):
        df = pl.from_pandas(df_in.reset_index() if hasattr(df_in, "reset_index") else df_in)
    else:
        df = df_in

    rename_map = {
        "ts_code": "symbol",
        "vol": "volume",
        "amt": "amount",
    }
    df = df.rename({k: v for k, v in rename_map.items() if k in df.columns})

    # datetime 列:优先用 timestamp(毫秒精度),其次 trade_time
    if "timestamp" in df.columns:
        df = df.with_columns(
            pl.from_epoch("timestamp", time_unit="ms").alias("datetime"),
        ).drop("timestamp")
        for drop_col in ("trade_time", "trade_date"):
            if drop_col in df.columns:
                df = df.drop(drop_col)
    elif "trade_time" in df.columns:
        df = df.rename({"trade_time": "datetime"})
        if "trade_date" in df.columns:
            df = df.drop("trade_date")
    elif "trade_date" in df.columns:
        df = df.rename({"trade_date": "datetime"})

    if "symbol" not in df.columns and default_symbol is not None:
        df = df.with_columns(pl.lit(default_symbol).alias("symbol"))

    # 类型规范:统一转 Datetime('us')
    if "datetime" in df.columns:
        dt_type = df.schema["datetime"]
        if not isinstance(dt_type, pl.Datetime) or dt_type.time_unit != "us":
            df = df.with_columns(pl.col("datetime").cast(pl.Datetime("us"), strict=False))

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))
    for col in ("volume", "amount"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    keep = [c for c in CANONICAL_MINUTE_COLS if c in df.columns]
    return df.select(keep)


def _datetime_to_ms(dt: datetime) -> int:
    """datetime → 毫秒时间戳 (供 SDK start_time / end_time 使用)。"""
    return int(dt.timestamp() * 1000)


def sync_minute_batch(
    symbols: list[str],
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    count: int | None = None,
    batch_size: int | None = None,
    rpm: int | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
    asset_type: str = "stock",
) -> pl.DataFrame:
    '批量拉取多股分钟 K(必盈 5 分钟, 走 provider 抽象)'
    from datetime import timedelta as _td

    from app.config import settings as _settings
    from app.data_providers.registry import get_provider

    provider = get_provider(getattr(_settings, "data_provider", "biying"))
    if start_time is None or end_time is None:
        # 必盈按区间取: 无区间时按 count 根5分钟K折算回溯天数(每日48根)兜底
        end_time = datetime.now()
        start_time = end_time - _td(days=max(1, (count or 1200) // 48))
    out: list[pl.DataFrame] = []
    interval = (60.0 / rpm) if rpm else 0

    if batch_size is None:
        chunks = [symbols]
    else:
        chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]

    for i, chunk in enumerate(chunks):
        if i > 0 and interval > 0 and len(chunks) > rpm:
            time.sleep(interval)
        try:
            df_chunk = provider.get_minute(chunk, start_time, end_time, asset_type, freq="5m")
        except Exception as e:
            logger.warning("分钟K批量拉取失败(%d 只): %s", len(chunk), e)
            continue

        if df_chunk is not None and not df_chunk.is_empty():
            # 必盈 datetime 是字符串, 统一转 Datetime 类型(与旧数据/视图对齐)
            if df_chunk.schema.get("datetime") == pl.Utf8:
                df_chunk = df_chunk.with_columns(
                    pl.col("datetime").str.to_datetime("%Y-%m-%d %H:%M:%S", strict=False)
                )
            out.append(df_chunk)

        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))

    if not out:
        return pl.DataFrame()
    return pl.concat(out, how="diagonal_relaxed")


def load_minute_with_fallback(repo, symbol: str, trade_date: date,
                              min_complete: int = 0, *, strict: bool = False) -> pl.DataFrame:
    '读某标的某日分钟K: 本地优先, 本地无/不完整则回退必盈实时抓(不落地)'
    local_err = None
    try:
        df = repo.get_minute(symbol, trade_date)
    except Exception as e:
        df, local_err = pl.DataFrame(), e
    incomplete = df is None or df.is_empty() or (min_complete and len(df) < min_complete)
    if incomplete:
        live = (fetch_minute_single(symbol, trade_date, strict=True) if strict
                else fetch_minute_single(symbol, trade_date))
        if live is not None and not live.is_empty():
            return live
    if strict and local_err is not None:
        raise local_err
    return df if df is not None else pl.DataFrame()


def fetch_minute_single(symbol: str, trade_date: date, asset_type: str = "stock",
                        *, strict: bool = False) -> pl.DataFrame:

    from datetime import datetime

    from app.config import settings as _settings
    from app.data_providers.registry import get_provider

    start_time = datetime(trade_date.year, trade_date.month, trade_date.day, 9, 25, 0)
    end_time = datetime(trade_date.year, trade_date.month, trade_date.day, 15, 5, 0)
    try:
        provider = get_provider(getattr(_settings, "data_provider", "biying"))
        df = provider.get_minute([symbol], start_time, end_time, asset_type, freq="5m")
    except Exception as e:
        logger.warning("fetch_minute_single(%s, %s) 拉取失败: %s", symbol, trade_date, e)
        if strict:
            raise
        return pl.DataFrame()

    if df is None or df.is_empty():
        return pl.DataFrame()
    # 必盈 datetime 为字符串, 统一转 Datetime(与批量路径一致)
    if df.schema.get("datetime") == pl.Utf8:
        df = df.with_columns(
            pl.col("datetime").str.to_datetime("%Y-%m-%d %H:%M:%S", strict=False)
        )
    return df


def fetch_adj_factor_single(symbol: str) -> pl.DataFrame:
    '从上游实时拉取单股除权因子(不写入本地), 用于单股 K 线即时前复权'
    tf = get_client()
    try:
        raw = tf.klines.ex_factors([symbol], as_dataframe=True, show_progress=False)
    except Exception as e:
        logger.warning("fetch_adj_factor_single(%s) 拉取失败: %s", symbol, e)
        return pl.DataFrame()
    return _normalize_adj_factor(raw)


def _latest_minute_datetime(repo: KlineRepository) -> datetime | None:
    """本地分钟 K 数据的最新时间。"""
    try:
        res = repo.execute_one("SELECT max(datetime) FROM kline_minute")
        if res and res[0]:
            d = res[0]
            if isinstance(d, datetime):
                return d
            return datetime.fromisoformat(str(d))
    except Exception:
        pass
    return None


def _cleanup_null_datetime_minute(repo: KlineRepository) -> None:
    """检测并清除 datetime 全为 null 的旧版分钟 K 数据(迁移用)。"""
    minute_dir = repo.store.data_dir / "kline_minute"
    if not minute_dir.exists():
        return
    try:
        row = repo.execute_one(
            "SELECT count(*) AS total, count(datetime) AS non_null FROM kline_minute"
        )
        if row and row[0] > 0 and (row[1] is None or row[1] == 0):
            # 全部 datetime 为 null — 清除所有分钟 K parquet
            n = 0
            for f in minute_dir.rglob("*.parquet"):
                f.unlink()
                n += 1
            logger.info("已清除 %d 个损坏的分钟K parquet 文件(datetime 全为 null)", n)
    except Exception as e:
        logger.debug("分钟K清理检查失败: %s", e)


def _migrate_symbol_to_date_partition(repo: KlineRepository) -> None:
    """将旧版 symbol= 分区迁移为 date= 分区。迁移完成后删除旧目录。"""
    minute_dir = repo.store.data_dir / "kline_minute"
    if not minute_dir.exists():
        return

    old_dirs = [d for d in minute_dir.iterdir() if d.is_dir() and d.name.startswith("symbol=")]
    if not old_dirs:
        return

    logger.info("正在把 %d 个 symbol= 分区的分钟K目录迁移为 date= 分区…", len(old_dirs))

    all_frames: list[pl.DataFrame] = []
    for sym_dir in old_dirs:
        for pq in sym_dir.glob("*.parquet"):
            try:
                df = pl.read_parquet(pq)
                if "datetime" in df.columns:
                    df = df.filter(pl.col("datetime").is_not_null())
                if not df.is_empty():
                    all_frames.append(df)
            except Exception:
                pass

    if not all_frames:
        # 数据全部不可用，直接删旧目录
        for d in old_dirs:
            d.mkdir(parents=True, exist_ok=True)
            for f in d.rglob("*"):
                if f.is_file():
                    f.unlink()
            d.rmdir()
        return

    combined = pl.concat(all_frames, how="diagonal_relaxed")
    combined = combined.unique(subset=["symbol", "datetime"], keep="last")

    # 按日期写新分区
    combined = combined.with_columns(pl.col("datetime").dt.date().alias("_trade_date"))
    for day_df in combined.partition_by("_trade_date"):
        trade_date = day_df["_trade_date"][0]
        out = minute_dir / f"date={trade_date}" / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        day_df = day_df.drop("_trade_date").sort("symbol", "datetime")
        day_df.write_parquet(out)

    # 删旧目录
    for d in old_dirs:
        for f in d.rglob("*"):
            if f.is_file():
                f.unlink()
        # 移除空目录
        try:
            d.rmdir()
        except OSError:
            pass

    logger.info("分钟K分区迁移完成: 共迁移 %d 行", combined.height)


def _minute_checkpoint_path(repo: KlineRepository):
    return repo.store.data_dir / "kline_minute" / ".sync_checkpoint.json"


def _load_minute_checkpoint(repo: KlineRepository) -> dict | None:
    """读断点: 返回 {start, end, done:set} 或 None。窗口存**完整 start/end** ——
    恢复时用检查点窗口(不重取全局最新, 否则前几批推进全局最新会让未完成股票漏原窗口数据)。"""
    import json
    p = _minute_checkpoint_path(repo)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("start") and d.get("end"):
            return {"start": d["start"], "end": d["end"], "done": set(d.get("done", []))}
    except Exception:
        pass
    return None


def _save_minute_checkpoint(repo: KlineRepository, start_iso: str, end_iso: str,
                            done: set[str]) -> None:
    import json
    p = _minute_checkpoint_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"start": start_iso, "end": end_iso, "done": sorted(done)},
                              ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)   # 原子写, 防写一半损坏检查点


def _clear_minute_checkpoint(repo: KlineRepository) -> None:
    p = _minute_checkpoint_path(repo)
    try:
        if p.exists():
            p.unlink()
    except Exception:
        pass


def _write_minute_chunk_parts(repo: KlineRepository, df: pl.DataFrame,
                              run_tag: str, chunk_i: int) -> int:
    '把一个 chunk 按日期分区写到**唯一 part 文件**(part-{tag}-{i}.parquet), 不读改写整日文件'
    df = df.with_columns(pl.col("datetime").dt.date().alias("_trade_date"))
    n = 0
    for day_df in df.partition_by("_trade_date"):
        trade_date = day_df["_trade_date"][0]
        out = repo.store.data_dir / "kline_minute" / f"date={trade_date}" / f"part-{run_tag}-{chunk_i}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        day_df.drop("_trade_date").sort("symbol", "datetime").write_parquet(out)
        n += day_df.height
    return n


def _compact_minute_partitions(repo: KlineRepository) -> None:
    """全部完成后: 把每个 date 下的 part.parquet + part-*.parquet 合并去重成单 part.parquet。"""
    base = repo.store.data_dir / "kline_minute"
    if not base.exists():
        return
    for date_dir in base.glob("date=*"):
        parts = sorted(date_dir.glob("part*.parquet"))
        if len(parts) <= 1:
            continue
        dfs = []
        broken = False
        for f in parts:
            try:
                dfs.append(pl.read_parquet(f))
            except Exception as e:
                # 有分片损坏 → 本日期跳过合并、保留全部原分片(此前静默忽略后把所有分片
                # 一起删掉 = 损坏分片里的数据不可恢复地丢失)。留待修复/重拉后再合并。
                logger.warning("分钟K分片损坏, 跳过 %s 合并(保留原分片): %s (%s)",
                               date_dir.name, f.name, e)
                broken = True
                break
        if broken or not dfs:
            continue
        merged = pl.concat(dfs, how="diagonal_relaxed")
        if "datetime" in merged.columns:
            merged = merged.filter(pl.col("datetime").is_not_null())
        merged = merged.unique(subset=["symbol", "datetime"], keep="last").sort("symbol", "datetime")
        tmp = date_dir / "part.parquet.tmp"
        merged.write_parquet(tmp)
        tmp.replace(date_dir / "part.parquet")
        for f in parts:
            if f.name != "part.parquet":
                try:
                    f.unlink()
                except Exception:
                    pass


def sync_and_persist_minute(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    days: int = 5,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    '同步分钟 K 并存到 Parquet(仅 raw,不前复权)'
    if not symbols or not capset.has(Cap.KLINE_MINUTE_BATCH):
        return 0

    # 迁移:旧版 _normalize_minute 未转换 timestamp→datetime,导致全部 datetime 为 null
    # 检测到后直接清除(这些数据无法使用)
    _cleanup_null_datetime_minute(repo)

    # 迁移:旧版按 symbol= 分区转为 date= 分区
    _migrate_symbol_to_date_partition(repo)

    lim = capset.limits(Cap.KLINE_MINUTE_BATCH)
    batch_size = lim.batch if lim and lim.batch else 100
    rpm = lim.rpm if lim else 30


    from app.config import settings as _settings
    from app.data_providers.registry import get_provider
    provider = get_provider(getattr(_settings, "data_provider", "biying"))

    ckpt = _load_minute_checkpoint(repo)
    if ckpt:
        start_time = datetime.fromisoformat(ckpt["start"])
        end_time = datetime.fromisoformat(ckpt["end"])
        done = ckpt["done"]
        logger.info("分钟K: 恢复检查点窗口 %s~%s, 已完成 %d 只", ckpt["start"], ckpt["end"], len(done))
    else:
        now = datetime.now()
        last_dt = _latest_minute_datetime(repo)
        start_time = last_dt if last_dt else now - timedelta(days=days)
        end_time = now
        done = set()
        _save_minute_checkpoint(repo, start_time.isoformat(), end_time.isoformat(), done)

    remaining = [s for s in symbols if s not in done]
    logger.info("分钟K同步: 窗口%s~%s, 总%d只, 已完成%d, 待拉%d",
                start_time.isoformat()[:16], end_time.isoformat()[:16],
                len(symbols), len(done), len(remaining))

    run_tag = datetime.now().strftime("%Y%m%d%H%M%S")
    chunks = [remaining[i:i + batch_size] for i in range(0, len(remaining), batch_size)]
    total_chunks = len(chunks)
    interval = (60.0 / rpm) if rpm else 0
    written = 0
    had_failure = False
    failed_syms: list[str] = []
    for ci, chunk in enumerate(chunks, 1):
        if ci > 1 and interval > 0 and total_chunks > rpm:
            time.sleep(interval)
        try:
            df = provider.get_minute(chunk, start_time, end_time, "stock", freq="5m")
        except Exception as e:
            logger.warning("分钟K批次 %d/%d 拉取失败(保留检查点续传, 不清): %s",
                           ci, total_chunks, e)
            had_failure = True   # 有失败 → 不清检查点, 下次续
            failed_syms.extend(chunk)   # 整批都没拿到, 一只都不能记进 done
            if on_chunk_done:
                on_chunk_done(ci, total_chunks)
            continue
        if df is not None and not df.is_empty():
            written += _write_minute_chunk_parts(repo, df, run_tag, ci)   # 唯一part, 不读改写


        chunk_failed = {s for s in (getattr(provider, "last_failed_minute_symbols", None) or [])
                        if s in set(chunk)}
        if chunk_failed:
            logger.warning("分钟K单标的失败(该批未整体报错, %d/%d 只, 留在检查点待续传): %s",
                           len(chunk_failed), len(chunk), sorted(chunk_failed))
            had_failure = True
            failed_syms.extend(s for s in chunk if s in chunk_failed)
        done.update(s for s in chunk if s not in chunk_failed)
        _save_minute_checkpoint(repo, start_time.isoformat(), end_time.isoformat(), done)
        if on_chunk_done:
            on_chunk_done(ci, total_chunks)   # 进度 + 取消检查(取消抛, 检查点已存可续)

    # 全部成功完成 → compact 合并去重 + 清检查点; 有失败/未全完成 → 保留检查点(下次续), 不假装成功
    if not had_failure and len(done) >= len(symbols):
        _compact_minute_partitions(repo)
        _clear_minute_checkpoint(repo)
    else:
        logger.warning("分钟K: 部分完成(已完成 %d/%d, 有失败=%s), 保留检查点续传, 未compact",
                       len(done), len(symbols), had_failure)

    # 刷新视图
    try:
        d = repo.store.data_dir.as_posix()
        repo.register_parquet_view("kline_minute", f"{d}/kline_minute/**/*.parquet")
    except Exception as e:
        logger.warning("刷新 kline_minute 视图失败: %s", e)

    logger.info("分钟K同步完成: %d 行(%d 只)", written, len(symbols))
    if had_failure:


        preview = ", ".join(failed_syms[:20])
        more = f" 等{len(failed_syms)}只" if len(failed_syms) > 20 else ""
        raise PartialSyncError(
            f"分钟K部分完成: 已写{written}行, 完成{len(done)}/{len(symbols)}只, "
            f"{len(failed_syms)}只拉取失败(失败标的: {preview}{more}; "
            f"检查点已保留, 重跑将续传)")
    return written
