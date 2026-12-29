'K线管道任务(extend_history/rebuild_enriched/extend_minute_history)取消协作'
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.services.pipeline_jobs import job_store


@pytest.fixture(autouse=True)
def _clean_job_store():
    yield

    job_store._active_jobs.clear()
    job_store._cancel_events.clear()
    job_store._active_id = None


def _fake_request():
    ns = SimpleNamespace
    capset = ns(has=lambda cap: True)

    async def _json():
        return {"value": 1, "unit": "month"}

    req = ns(app=ns(state=ns(repo=ns(), capabilities=capset)))
    req.json = _json
    return req


async def _run_and_drain(coro):
    """跑被测协程, 并等它内部 asyncio.create_task 调度的后台任务真正跑完。"""
    pending = []
    real_create_task = asyncio.create_task

    def _capture(c):
        t = real_create_task(c)
        pending.append(t)
        return t

    import unittest.mock as mock
    with mock.patch("asyncio.create_task", side_effect=_capture):
        result = await coro
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return result


def test_precancelled_job_skips_expensive_work(monkeypatch):
    """启动前已取消: 计算函数一次都不该被调用, 任务落 cancelled 终态。"""
    from app.api import kline

    job_id, _ = job_store.create()
    assert job_store.request_cancel(job_id) == "cancelling"
    monkeypatch.setattr(job_store, "create", lambda **kw: (job_id, False))

    called = {"n": 0}

    def _fake_run_extend_history(*a, **kw):
        called["n"] += 1
        return {"written": 1}

    monkeypatch.setattr("app.services.extend_history.run_extend_history",
                        _fake_run_extend_history)

    asyncio.run(_run_and_drain(kline.extend_history(_fake_request())))

    assert called["n"] == 0, "启动前已取消, 计算函数不该被执行"
    job = job_store.get(job_id)
    assert job["status"] == "cancelled"


def test_mutation_ignoring_start_result_would_run_expensive_work(monkeypatch):
    """变异: 把 start() 的返回值检查去掉(修复前的写法), 计算函数必须被真的调用
    ——证明上面的用例测到了这次修复的点子上, 不是凭空断言。"""
    from app.services.pipeline_jobs import TaskCancelled

    job_id, _ = job_store.create()
    job_store.request_cancel(job_id)

    called = {"n": 0}

    def _fake_run_extend_history(repo, capset, value, unit, on_progress=None):
        called["n"] += 1
        return {"written": 1}

    async def _pre_fix_task():
        job_store.start(job_id)
        loop = asyncio.get_event_loop()

        def progress(stage, pct, msg, stage_pct=None, skip_log=False):
            job_store.progress(job_id, stage, pct, msg,
                               stage_pct=stage_pct, skip_log=skip_log)

        try:
            result = await loop.run_in_executor(
                None, lambda: _fake_run_extend_history(None, None, 1, "month",
                                                       on_progress=progress))
            job_store.succeed(job_id, result)
        except TaskCancelled:
            job_store.mark_cancelled(job_id)

    asyncio.run(_pre_fix_task())
    assert called["n"] == 1, "还原的修复前写法必须复现'启动前取消仍执行计算', 否则本用例没测到点子上"

    assert job_store.get(job_id)["status"] == "cancelled"


def test_midrun_cancellation_stops_before_later_batches(monkeypatch):
    """批次间取消: progress() 命中取消应立即抛出, 后续批次不再执行。"""
    job_id, _ = job_store.create()
    monkeypatch.setattr(job_store, "create", lambda **kw: (job_id, False))

    batches_done = []

    def _fake_run_extend_history(repo, capset, value, unit, on_progress=None):
        on_progress("extend_history", 10, "batch1")
        batches_done.append("batch1")
        job_store.request_cancel(job_id)
        on_progress("extend_history", 50, "batch2")
        batches_done.append("batch2")
        return {"written": 1}

    monkeypatch.setattr("app.services.extend_history.run_extend_history",
                        _fake_run_extend_history)

    from app.api import kline
    asyncio.run(_run_and_drain(kline.extend_history(_fake_request())))

    assert batches_done == ["batch1"], f"batch2 不该执行, 实际={batches_done}"
    assert job_store.get(job_id)["status"] == "cancelled"
