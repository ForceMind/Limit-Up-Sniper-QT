'内存回收(malloc_trim): 互斥/最小间隔/失败不外抛/定时任务注册'

from __future__ import annotations

import threading

import pytest

from app.services import memory_trim as mt


class _Libc:
    def __init__(self, boom=False):
        self.calls, self.boom = 0, boom

    def malloc_trim(self, n):
        self.calls += 1
        if self.boom:
            raise OSError("没有 malloc_trim")
        return 1


@pytest.fixture(autouse=True)
def _reset():
    mt._last[0] = float("-inf")
    yield
    mt._last[0] = float("-inf")


def test_trim_calls_libc_once_then_respects_min_interval():
    libc, t = _Libc(), [100.0]
    assert mt.trim("a", libc=libc, clock=lambda: t[0]) is True
    t[0] += mt.MIN_INTERVAL_S - 1
    assert mt.trim("b", libc=libc, clock=lambda: t[0]) is False, (
        "间隔内的第二次必须被挡住, 不能叠加"
    )
    t[0] += 2
    assert mt.trim("c", libc=libc, clock=lambda: t[0]) is True
    assert libc.calls == 2


def test_trim_failure_is_swallowed_and_does_not_block_next_time():
    t = [0.0]
    assert mt.trim("x", libc=_Libc(boom=True), clock=lambda: t[0]) is False, (
        "失败只返回 False, 不能抛进调用方"
    )
    assert mt._lock.acquire(blocking=False), "失败后锁必须释放, 否则以后永远回收不了"
    mt._lock.release()


def test_concurrent_trim_is_refused_not_queued():
    libc = _Libc()
    with mt._lock:
        assert mt.trim("y", libc=libc) is False
    assert libc.calls == 0


def test_register_job_adds_interval_job_and_survives_scheduler_error():
    class _S:
        def __init__(self, boom=False):
            self.jobs, self.boom = [], boom

        def add_job(self, fn, trigger, **kw):
            if self.boom:
                raise RuntimeError("调度器坏了")
            self.jobs.append((fn, trigger, kw))

    s = _S()
    mt.register_job(s)
    fn, trigger, kw = s.jobs[0]
    assert (
        fn is mt.trim
        and trigger == "interval"
        and kw["minutes"] == mt.INTERVAL_MIN
        and kw["id"] == "memory_trim"
    )
    mt.register_job(_S(boom=True))


def test_trim_async_runs_in_a_background_thread():
    seen = []
    orig = mt.trim
    try:
        mt.trim = lambda reason, **k: seen.append((reason, threading.current_thread().name))
        mt.trim_async("t")
        for _ in range(100):
            if seen:
                break
            threading.Event().wait(0.02)
    finally:
        mt.trim = orig
    assert seen and seen[0][1] == "memory-trim", (
        "必须在后台线程里跑, 调用方(管道线程)不能被换页拖住"
    )
