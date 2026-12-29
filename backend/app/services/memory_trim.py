'把 glibc 分配器留住没还给系统的内存归还(malloc_trim)'

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

MIN_INTERVAL_S = 30.0  # 两次回收之间的最小间隔
INTERVAL_MIN = 20  # 定时回收周期
FIRST_DELAY_S = 120  # 启动后首次回收: 等启动加载(refresh_cache 等)结束

_lock = threading.Lock()
_last = [float("-inf")]


def _footprint_mb() -> float | None:
    """本进程匿名内存合计 = 常驻 + 交换(读 /proc/self/status, 很便宜)。读不到返回 None。"""
    try:
        txt = open("/proc/self/status", encoding="utf-8").read()
    except OSError:
        return None
    vals = {}
    for ln in txt.splitlines():
        if ln.startswith(("VmRSS:", "VmSwap:")):
            vals[ln.split(":")[0]] = int(ln.split()[1]) / 1024
    return sum(vals.values()) if vals else None


def trim(reason: str, *, libc=None, clock=time.monotonic) -> bool:
    """回收一次。返回是否真的调了 malloc_trim; 被互斥/间隔挡住、或平台没有 malloc_trim 时返回 False, 任何异常都不外抛。"""
    if not _lock.acquire(blocking=False):
        return False
    try:
        now = clock()
        if now - _last[0] < MIN_INTERVAL_S:
            return False
        _last[0] = now
        if libc is None:
            import ctypes

            libc = ctypes.CDLL("libc.so.6")
        before = _footprint_mb()
        t0 = time.perf_counter()
        libc.malloc_trim(0)
        after = _footprint_mb()
        if before is not None and after is not None:
            logger.info(
                "内存回收(%s): 常驻+交换 %.0f→%.0f MB, 耗时 %.1fs",
                reason,
                before,
                after,
                time.perf_counter() - t0,
            )
        else:
            logger.info(
                "内存回收(%s): 已调用 malloc_trim, 耗时 %.1fs", reason, time.perf_counter() - t0
            )
        return True
    except Exception as e:  # 没有 libc.so.6(非 glibc)等: 内存回收是优化, 失败不能影响主流程
        logger.warning("内存回收(%s)失败, 已忽略: %s", reason, e)
        return False
    finally:
        _lock.release()


def trim_async(reason: str) -> None:
    """在后台守护线程里回收, 调用方不等待(换出的内存要换回来再释放, 可能很慢)。"""
    threading.Thread(target=trim, args=(reason,), daemon=True, name="memory-trim").start()


def register_job(scheduler) -> None:
    """注册定时回收: 启动 FIRST_DELAY_S 秒后首次, 之后每 INTERVAL_MIN 分钟一次。注册失败只记日志。"""
    from datetime import datetime, timedelta

    try:
        scheduler.add_job(
            trim,
            "interval",
            args=["定时"],
            minutes=INTERVAL_MIN,
            id="memory_trim",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
            next_run_time=datetime.now().astimezone() + timedelta(seconds=FIRST_DELAY_S),
        )
    except Exception as e:
        logger.warning("内存回收任务注册失败: %s", e)
