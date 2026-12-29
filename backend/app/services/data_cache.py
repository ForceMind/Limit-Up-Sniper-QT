from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

TABLE_TTL = 30.0        # 兜底 TTL, 即使没人调 invalidate 也会过期
TABLE_TTL_LARGE = 120.0  # 大表(分钟K等)单独 TTL, 避免多分区聚合反复重算
STORAGE_TTL = 60.0       # storage 文件扫描独立 TTL, stage 写完不触发重算
LARGE_TABLES = {"minute"}

_TABLES = ("daily", "enriched", "index_daily", "index_enriched", "index_instruments",
           "etf_daily", "etf_enriched", "etf_instruments", "minute", "adj_factor",
           "instruments", "financials")


class _DataCache:
    """可变容器(避免标量 global 赋值断引用), api/data.py 与本模块共享同一实例。"""

    def __init__(self) -> None:
        self.storage: dict[str, Any] | None = None
        self.storage_ts: float = 0.0
        self.storage_lock = threading.Lock()
        self.tables: dict[str, dict | None] = dict.fromkeys(_TABLES)
        self.tables_ts: dict[str, float] = dict.fromkeys(_TABLES, 0.0)
        self.tables_lock = threading.Lock()
        self.last_finished: dict[str, str | None] | None = None
        self.last_finished_lock = threading.Lock()


cache = _DataCache()


def invalidate_data_cache(table: str | None = None) -> None:
    '数据写入/清除后调用'
    with cache.tables_lock:
        if table is None:
            cache.storage = None
            cache.storage_ts = 0.0
            cache.last_finished = None
            for k in cache.tables:
                cache.tables[k] = None
                cache.tables_ts[k] = 0.0
        elif table in cache.tables:
            cache.tables[table] = None
            cache.tables_ts[table] = 0.0


def invalidate_storage_cache() -> None:
    """向后兼容入口 — 清全部缓存。新代码请用 invalidate_data_cache(table)。"""
    invalidate_data_cache(None)


def get_table_stats(name: str, fetch: Callable[[], dict | None]) -> dict | None:
    """走 TTL+事件 双重缓存。fetch 在锁外执行避免阻塞别的请求。"""
    ttl = TABLE_TTL_LARGE if name in LARGE_TABLES else TABLE_TTL
    now = time.time()
    with cache.tables_lock:
        cached = cache.tables.get(name)
        cached_ts = cache.tables_ts.get(name, 0.0)
        if cached is not None and (now - cached_ts) < ttl:
            return cached

    fresh = fetch()

    with cache.tables_lock:
        cache.tables[name] = fresh
        cache.tables_ts[name] = now
    return fresh
