'quant 公共只读接口(市场页)的 stale-while-revalidate 缓存'
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

MAX_STALE_TRADING = 900.0        # 盘中: 刷新持续失败超过 15 分钟就不再返回旧值
MAX_STALE_OFF_HOURS = 43200.0    # 盘外: 数据基本不变, 放宽到 12 小时
_MAX_KEYS = 64                   # key 必须是代码常量; 越界说明有人拿请求参数拼了 key

HEARTBEAT_TRADING_S = 300.0
HEARTBEAT_OFF_S = 3600.0

_now = time.monotonic
_entries: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_refreshing: set[str] = set()
_cold_locks: dict[str, threading.Lock] = {}
_refresh_token = threading.Lock()


class NotCacheable(Exception):
    """compute 抛它: value 可以返回给调用方, 但不进缓存、不覆盖已有旧值。"""

    def __init__(self, value):
        super().__init__("not cacheable")
        self.value = value


def enabled() -> bool:
    """`QUANT_SWR=0`(或 false/off/no)一键回落到原路径(各接口自带的 TTL 缓存)。"""
    return os.environ.get("QUANT_SWR", "1").strip().lower() not in ("0", "false", "off", "no")


def heartbeat_enabled() -> bool:
    """`QUANT_SWR_HEARTBEAT=0`(或 false/off/no)关闭保底心跳; 同 QUANT_SWR, 启动时读。"""
    return os.environ.get("QUANT_SWR_HEARTBEAT", "1").strip().lower() not in ("0", "false", "off", "no")


def heartbeat_interval(now=None) -> float:
    from datetime import datetime

    from app.services.trade_calendar import is_trading_day
    now = now or datetime.now()
    if is_trading_day(now.date()) and 9 <= now.hour < 17:
        return HEARTBEAT_TRADING_S
    return HEARTBEAT_OFF_S


def run_heartbeat(warm: Callable[[], int], *, interval_fn: Callable[[], float] = heartbeat_interval,
                  stop: threading.Event | None = None) -> None:
    '保底心跳: 每隔一个周期调用 warm(只刷新已过期的 key), 让无人访问时缓存也保持新鲜'
    stop = stop or threading.Event()
    while not stop.wait(interval_fn()):
        try:
            n = warm()
            if n:
                logger.info("quant SWR 心跳: 本轮刷新 %s 个 key", n)
        except Exception as e:
            logger.warning("quant SWR 心跳失败(下一轮继续): %s", e)


def _max_stale() -> float:
    from app.services.intraday_signal import in_trading_window
    return MAX_STALE_TRADING if in_trading_window() else MAX_STALE_OFF_HOURS


def _cold_lock(key: str) -> threading.Lock:
    with _lock:
        lk = _cold_locks.get(key)
        if lk is None:
            if len(_cold_locks) >= _MAX_KEYS:
                raise RuntimeError("quant SWR key 过多: key 必须是代码常量, 不能由请求参数拼出")
            lk = _cold_locks[key] = threading.Lock()
        return lk


def _store(key: str, value: object) -> None:
    with _lock:
        _entries[key] = (_now(), value)


def _fresh(key: str, ttl: float) -> bool:
    with _lock:
        ent = _entries.get(key)
    return ent is not None and _now() - ent[0] < ttl


def _compute_serial(compute: Callable[[bool], object]) -> tuple[object, float]:
    """后台刷新/预热的计算(force=True), 全局串行; 耗时只计拿到令牌之后, 不含排队。"""
    with _refresh_token:
        t0 = _now()
        value = compute(True)
        return value, _now() - t0


def _refresh_bg(key: str, compute: Callable[[bool], object], ttl: float) -> None:
    try:
        with _cold_lock(key):
            if _fresh(key, ttl):        # 等冷锁期间冷路径已经算好
                return
            value, dt = _compute_serial(compute)
            _store(key, value)
        logger.info("quant SWR 刷新 %s 完成 %.2fs", key, dt)
    except NotCacheable:
        logger.info("quant SWR 刷新 %s: 结果不可缓存(空/不可用), 保留旧值", key)
    except Exception as e:
        logger.warning("quant SWR 刷新 %s 失败(保留旧值直到超过最大陈旧): %s", key, e)
    finally:
        with _lock:
            _refreshing.discard(key)


def _kick_refresh(key: str, compute: Callable[[bool], object], ttl: float) -> None:
    with _lock:
        if key in _refreshing:
            return
        _refreshing.add(key)
    try:
        threading.Thread(target=_refresh_bg, args=(key, compute, ttl), daemon=True).start()
    except Exception as e:      # 线程资源耗尽等: 旧值仍在有效期内, 不让请求 500, 也不把 key 永远标成"刷新中"
        with _lock:
            _refreshing.discard(key)
        logger.warning("quant SWR 起后台刷新线程失败(本次继续用旧值): %s: %s", key, e)


def get(key: str, compute: Callable[[bool], object], *, ttl: float,
        max_stale: float | None = None) -> tuple[object, float]:
    '返回 (值, 年龄秒)'
    limit = _max_stale() if max_stale is None else max_stale
    with _lock:
        ent = _entries.get(key)
    if ent is not None:
        age = _now() - ent[0]
        if age <= limit:
            if age >= ttl:
                _kick_refresh(key, compute, ttl)
            return ent[1], age
    with _cold_lock(key):
        with _lock:
            ent = _entries.get(key)
        if ent is not None:
            age = _now() - ent[0]
            if age < ttl:              # 等锁期间别的线程(含后台刷新/预热)已算好
                return ent[1], age
        try:
            value = compute(False)
        except NotCacheable as nc:
            return nc.value, 0.0
        _store(key, value)
        return value, 0.0


def prewarm(key: str, compute: Callable[[bool], object], *, ttl: float) -> bool:
    """启动预热/心跳: 失败/不可缓存仅跳过(首击退回同步算一次), 不抛。与冷路径共用冷锁, 不会算两份。

    返回是否实际重新计算并写入了缓存(已新鲜、失败、不可缓存都是 False)。
    """
    try:
        with _cold_lock(key):
            if _fresh(key, ttl):
                return False
            value, dt = _compute_serial(compute)
            _store(key, value)
    except NotCacheable:
        logger.info("quant 预热 %s: 结果不可缓存(空/不可用), 跳过", key)
        return False
    except Exception as e:
        logger.warning("quant 预热 %s 失败(首击将同步算一次): %s", key, e)
        return False
    logger.info("quant 预热 %s 完成 %.2fs", key, dt)
    return True


def clear() -> None:
    """测试用。"""
    with _lock:
        _entries.clear()
        _refreshing.clear()
        _cold_locks.clear()
