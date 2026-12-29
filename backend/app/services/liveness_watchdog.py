from __future__ import annotations

import asyncio
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)


HEARTBEAT_INTERVAL_S = 5.0
STALE_THRESHOLD_S = 60.0
CHECK_INTERVAL_S = 5.0

_last_heartbeat = [time.monotonic()]
_stop_flag = threading.Event()
_watchdog_thread: threading.Thread | None = None

# 判定假死后要做的事 —— 默认真退出进程, 测试monkeypatch 成别的可验证行为(不能真的
# 在 pytest 进程里调 os._exit, 会直接杀掉测试运行器)。
_on_stale = lambda: os._exit(1)  # noqa: E731 - 就是要能被 monkeypatch 整个替换


def _is_stale(now: float, last_heartbeat: float, threshold: float) -> bool:
    """纯函数, 不摸时间/线程/进程 —— 判活逻辑本身要能脱离所有基础设施单独测。"""
    return (now - last_heartbeat) > threshold


async def heartbeat_task(interval: float = HEARTBEAT_INTERVAL_S) -> None:
    """异步心跳: 只要事件循环还在正常调度协程, 这个循环就按周期把时间戳往前推。
    循环被同步阻塞冻住 → 这个协程也停摆 → 心跳不再前进 → 看门狗线程据此判"假死"。
    """
    try:
        while True:
            _last_heartbeat[0] = time.monotonic()
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        pass   # 正常关闭流程取消, 不是假死, 静默退出即可


def _watchdog_loop(threshold: float, check_interval: float) -> None:
    while not _stop_flag.wait(check_interval):
        now = time.monotonic()
        if _is_stale(now, _last_heartbeat[0], threshold):
            logger.critical(
                "存活心跳已 %.0f 秒未更新(阈值 %.0f秒) —— 事件循环大概率被同步阻塞"
                "冻住, 自愈退出交给 restart:unless-stopped 拉起新进程",
                now - _last_heartbeat[0], threshold)
            _on_stale()
            return   # 测试里 _on_stale 不真退出时, 循环到此为止, 不重复报警


def start(threshold: float = STALE_THRESHOLD_S,
         check_interval: float = CHECK_INTERVAL_S) -> None:
    """lifespan 启动时调一次: 起看门狗线程(独立于事件循环, 事件循环冻住也照跑)。"""
    global _watchdog_thread
    _stop_flag.clear()
    _last_heartbeat[0] = time.monotonic()
    _watchdog_thread = threading.Thread(
        target=_watchdog_loop, args=(threshold, check_interval),
        daemon=True, name="liveness-watchdog")
    _watchdog_thread.start()


def stop() -> None:
    """lifespan 关闭时调一次: 走到这里说明是正常关闭(事件循环没冻住), 停看门狗线程。"""
    _stop_flag.set()
