'自选股服务(§6.1)'
from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from app.config import settings
from app.datacore.capabilities import Cap, CapabilitySet
from app.datacore.client import get_client
from app.services.atomic_io import atomic_write_via, path_lock

logger = logging.getLogger(__name__)

_EMPTY_SCHEMA = {"symbol": pl.Utf8, "added_at": pl.Utf8, "note": pl.Utf8}


def _path() -> Path:
    p = settings.data_dir / "user_data" / "watchlist.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _read(p: Path) -> pl.DataFrame:
    """裸读, 只在已持有 `path_lock(p)` 时调用 —— 否则读到的可能是别的线程改动中的旧值。"""
    if not p.exists():
        return pl.DataFrame(schema=_EMPTY_SCHEMA)
    df = pl.read_parquet(p)
    return df if not df.is_empty() else pl.DataFrame(schema=_EMPTY_SCHEMA)


def _write(p: Path, df: pl.DataFrame) -> None:
    atomic_write_via(p, lambda tmp: df.write_parquet(tmp))


def list_symbols() -> list[dict]:
    p = _path()
    if not p.exists():
        return []
    # 纯读不需要锁(atomic_write_via 保证任何时刻文件都是某次完整写入的结果, 不会读到
    # 半截); 但仍可能读到"正被替换掉的旧版本"—— 这里只是列表展示, 差一次写入延迟可接受。
    with path_lock(p):
        return _read(p).to_dicts()


def _upsert_front(df: pl.DataFrame, symbol: str, note: str) -> pl.DataFrame:
    """把 symbol 挪到/插入到最前面(已存在则先移除旧行, 保持"最近操作在前")。"""
    if symbol in df["symbol"].to_list():
        df = df.filter(pl.col("symbol") != symbol)
    new_row = pl.DataFrame({
        "symbol": [symbol],
        "added_at": [datetime.now(UTC).isoformat(timespec="seconds")],
        "note": [note],
    })
    return pl.concat([new_row, df], how="diagonal_relaxed")


def add(symbol: str, note: str = "") -> list[dict]:
    p = _path()
    with path_lock(p):
        out = _upsert_front(_read(p), symbol, note)
        _write(p, out)
        return out.to_dicts()


def add_batch(symbols: list[str], note: str = "") -> list[dict]:

    p = _path()
    with path_lock(p):
        df = _read(p)
        for sym in symbols:
            df = _upsert_front(df, sym, note)
        _write(p, df)
        return df.to_dicts()


def remove(symbol: str) -> list[dict]:
    p = _path()
    with path_lock(p):
        if not p.exists():
            return []
        df = _read(p).filter(pl.col("symbol") != symbol)
        _write(p, df)
        return df.to_dicts()


def move_to_top(symbol: str) -> list[dict]:
    p = _path()
    with path_lock(p):
        if not p.exists():
            return []
        df = _read(p)
        if df.is_empty() or symbol not in df["symbol"].to_list():
            return df.to_dicts()
        target = df.filter(pl.col("symbol") == symbol)
        rest = df.filter(pl.col("symbol") != symbol)
        out = pl.concat([target, rest], how="diagonal_relaxed")
        _write(p, out)
        return out.to_dicts()


def clear() -> int:
    """清空自选列表。返回移除的数量。"""
    p = _path()
    with path_lock(p):
        if not p.exists():
            return 0
        count = _read(p).height
        if count > 0:
            _write(p, pl.DataFrame(schema=_EMPTY_SCHEMA))
        return count


def fetch_quotes(symbols: list[str], capset: CapabilitySet, timeout_s: float = 8.0) -> list[dict]:
    """拉取实时行情。

    优先用 quote.batch;否则降级为 quote.by_symbol 单股请求。
    timeout_s: 单批次请求超时(秒)，防止 API 卡死阻塞整个请求。
    """
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FuturesTimeout

    if not symbols:
        return []

    tf = get_client()
    quotes: list[dict] = []

    # 走 batch
    batch_size = 5
    if capset.has(Cap.QUOTE_BATCH):
        lim = capset.limits(Cap.QUOTE_BATCH)
        batch_size = lim.batch if lim and lim.batch else 50
    elif capset.has(Cap.QUOTE_BY_SYMBOL):
        lim = capset.limits(Cap.QUOTE_BY_SYMBOL)
        batch_size = lim.batch if lim and lim.batch else 5
    else:


        return []

    chunks = [symbols[i:i + batch_size] for i in range(0, len(symbols), batch_size)]

    # 用线程池为每个批次加超时保护
    pool = ThreadPoolExecutor(max_workers=1)
    for chunk in chunks:
        try:
            future = pool.submit(tf.quotes.get, symbols=chunk, as_dataframe=True)
            raw = future.result(timeout=timeout_s)
            if raw is None or len(raw) == 0:
                continue
            df = pl.from_pandas(raw)
            rename_map = {
                "last_price": "price",
                "ext.change_pct": "pct",
                "ext.name": "name",
            }
            df = df.rename({k: v for k, v in rename_map.items() if k in df.columns})
            quotes.extend(df.to_dicts())
        except FuturesTimeout:
            logger.warning("行情拉取超时 (%.1fs), 涉及 %d 个 symbol", timeout_s, len(chunk))
            break  # 超时后不再尝试后续批次
        except Exception as e:
            logger.warning("行情拉取失败, 涉及 %d 个 symbol: %s", len(chunk), e)
    pool.shutdown(wait=False)

    return quotes
