from __future__ import annotations

import threading
import time

import pytest

from app.services import liveness_watchdog as lw


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    """每个用例前重置模块级状态, 且强制 `_on_stale` 不能是真的 os._exit ——
    忘了 monkeypatch 就直接报错, 不能悄悄跑真退出。"""
    lw._stop_flag.clear()
    lw._last_heartbeat[0] = time.monotonic()

    def _must_be_patched():
        raise AssertionError("_on_stale 没有被 monkeypatch 掉, 差点在测试里真退出进程")
    monkeypatch.setattr(lw, "_on_stale", _must_be_patched)
    yield
    lw._stop_flag.set()


def test_is_stale_pure_logic():
    assert lw._is_stale(now=100.0, last_heartbeat=50.0, threshold=60.0) is False
    assert lw._is_stale(now=200.0, last_heartbeat=50.0, threshold=60.0) is True
    assert lw._is_stale(now=110.0, last_heartbeat=50.0, threshold=60.0) is False, (
        "恰好等于阈值不该判定过期(用 > 不是 >=, 避免抖动在边界反复判定)")


async def test_heartbeat_task_advances_the_timestamp():
    import asyncio
    lw._last_heartbeat[0] = 0.0
    task = asyncio.create_task(lw.heartbeat_task(interval=0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert lw._last_heartbeat[0] > 0.0, "心跳任务没有推进时间戳"


def test_watchdog_triggers_on_stale_heartbeat():
    """核心场景: 心跳长时间不更新(模拟事件循环冻住) → 看门狗必须判定假死并动作。"""
    triggered = threading.Event()

    import app.services.liveness_watchdog as lw_mod
    lw_mod._on_stale = triggered.set

    lw.start(threshold=0.05, check_interval=0.02)

    assert triggered.wait(timeout=2.0), "心跳过期后看门狗没有触发自愈动作"
    lw.stop()


def test_watchdog_does_not_trigger_while_heartbeat_is_fresh():
    """反向锁: 心跳持续更新时(模拟事件循环健康)不该被误判假死。"""
    triggered = threading.Event()
    lw._on_stale = triggered.set

    stop_heartbeat = threading.Event()

    def keep_alive():
        while not stop_heartbeat.is_set():
            lw._last_heartbeat[0] = time.monotonic()
            time.sleep(0.01)

    t = threading.Thread(target=keep_alive, daemon=True)
    t.start()
    lw.start(threshold=0.1, check_interval=0.02)
    triggered_early = triggered.wait(timeout=0.5)
    stop_heartbeat.set()
    lw.stop()
    assert not triggered_early, "心跳一直在更新却被误判成假死"


def test_stop_prevents_further_triggering():
    """正常关闭流程调用 stop() 之后, 看门狗线程必须真的停下 —— 不能停了个寂寞, 后台
    还在跑然后某次误报(比如下一个测试用例复用了模块状态)。"""
    triggered = threading.Event()
    lw._on_stale = triggered.set

    lw.start(threshold=0.05, check_interval=0.02)
    lw.stop()
    time.sleep(0.2)
    assert not lw._watchdog_thread.is_alive(), "stop() 之后看门狗线程仍在运行"
    assert not triggered.is_set(), "stop() 之后不该再触发(线程已经该退出了)"
