'前端快照的 stale-while-revalidate 缓存(通用基础设施)'
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

DEFAULT_TTL = 20.0
_MAX_KEYS = 8

_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()
_REFRESHING: set[str] = set()   # 进行中的后台刷新(去重, 防每个过期请求都起线程)


_COLD_LOCKS: dict[str, threading.Lock] = {}
_COLD_REGISTRY = threading.Lock()
_MAX_COLD_LOCKS = 64


_MAX_COLD = 2
_COLD_WAIT = 10.0
_COLD_SLOTS = threading.BoundedSemaphore(_MAX_COLD)

# 冷启动**准入**上限: 允许同时停留在冷启动路径(含排队)的请求数。与 _MAX_COLD 不是一回事
# —— 那个限的是"同时在算几个"(CPU), 这个限的是"同时占着几个请求线程"(可用性)。过载时
# 必须快速失败而不是排队, 否则 worker 被排队请求占满, 已缓存的正常请求也进不来。
_MAX_WAITERS = 8
_admitted = [0]
_ADMIT_LOCK = threading.Lock()


class SnapshotBusy(RuntimeError):
    """冷启动重算并发已满 —— 调用方应回 503 让客户端稍后重试, 别排队等死。"""


def _cold_lock(key: str) -> threading.Lock:
    '取该 key 的冷启动锁; 注册表已满且无可回收项时抛 SnapshotBusy(**不新建**)'
    with _COLD_REGISTRY:
        lk = _COLD_LOCKS.get(key)
        if lk is not None:
            return lk
        if len(_COLD_LOCKS) >= _MAX_COLD_LOCKS:
            # 先回收**当前没人持有**的: 正在被等待的锁一旦从注册表删掉, 后来者会新建一把
            # 并与等待者同时进入 compute, single-flight 就白做了。
            for k in [k for k, v in _COLD_LOCKS.items() if not v.locked()]:
                del _COLD_LOCKS[k]
            if len(_COLD_LOCKS) >= _MAX_COLD_LOCKS:
                raise SnapshotBusy("快照冷启动排队已满, 请稍后重试")
        lk = threading.Lock()
        _COLD_LOCKS[key] = lk
        return lk


def _store(key: str, value: dict) -> None:
    with _LOCK:
        _CACHE[key] = (time.monotonic(), value)
        if len(_CACHE) > _MAX_KEYS:   # 限大小: 只留最近几个 key
            oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
            _CACHE.pop(oldest, None)


def _refresh_bg(key: str, compute: Callable[[], dict]) -> None:
    try:
        _store(key, compute())
    except Exception as e:
        logger.warning("快照后台刷新失败(保留旧缓存): %s", e)
    finally:
        with _LOCK:
            _REFRESHING.discard(key)


def get_or_stale(key: str, compute: Callable[[], dict], ttl: float = DEFAULT_TTL) -> dict:
    """SWR 取值: 命中(含过期)立即返回缓存, 过期时后台刷新; 完全无缓存才同步算一次。

    compute: 无参可调用(调用方用闭包绑好 request/as_of), 返回要缓存的 dict。
    """
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit:
            if now - hit[0] >= ttl and key not in _REFRESHING:
                _REFRESHING.add(key)
                threading.Thread(target=_refresh_bg, args=(key, compute), daemon=True).start()
            return hit[1]


    with _ADMIT_LOCK:
        if _admitted[0] >= _MAX_WAITERS:
            raise SnapshotBusy("快照冷启动排队已满, 请稍后重试")
        _admitted[0] += 1
    try:
        with _cold_lock(key):
            with _LOCK:                   # 二次检查: 等锁期间别的线程可能已算好
                hit = _CACHE.get(key)
                if hit:
                    return hit[1]
            if not _COLD_SLOTS.acquire(timeout=_COLD_WAIT):
                raise SnapshotBusy("快照冷启动重算繁忙, 请稍后重试")
            try:
                with _LOCK:               # 三次检查: 等全局闸期间可能已被别的 key 路径填好
                    hit = _CACHE.get(key)
                    if hit:
                        return hit[1]
                value = compute()
                _store(key, value)
                return value
            finally:
                _COLD_SLOTS.release()
    finally:
        with _ADMIT_LOCK:
            _admitted[0] -= 1


def prewarm(key: str, compute: Callable[[], dict]) -> None:
    """启动预热: 冷启动前把缓存填好, 消除首击并发同步重算(main.py lifespan 调)。"""
    try:
        _store(key, compute())
    except Exception as e:
        logger.warning("快照预热失败(首击将同步算一次): %s", e)


def clear() -> None:
    """测试用: 清空缓存与刷新标记。"""
    with _LOCK:
        _CACHE.clear()
        _REFRESHING.clear()
    with _COLD_REGISTRY:
        _COLD_LOCKS.clear()
    with _ADMIT_LOCK:
        _admitted[0] = 0
