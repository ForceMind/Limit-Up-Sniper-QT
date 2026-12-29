'进程关闭时的任务收尾(缺陷1): 先发协作式取消, 有上限地等, 最后才关线程池'
from __future__ import annotations

import time
from pathlib import Path

from app.services import pipeline_jobs as pj
from app.services.pipeline_jobs import JobStore


def _store(tmp_path):
    return JobStore(store_dir=tmp_path / "jobs")


def test_shutdown_cancels_running_task(tmp_path):
    """关闭时活跃任务应收到取消并协作退出(而不是被干等到跑完)。"""
    js = _store(tmp_path)

    def job(ctx):
        for i in range(400):
            ctx.progress("loop", i, "step")
            time.sleep(0.01)
        return "done"

    tid, _ = js.submit("unittest", job)
    time.sleep(0.1)
    t0 = time.monotonic()
    res = js.cancel_active_and_wait(timeout=3.0)
    elapsed = time.monotonic() - t0

    assert res["cancelled"] == 1, f"活跃任务没收到取消: {res}"
    assert res["timed_out"] is False, f"任务没在宽限期内退出: {res}"
    assert elapsed < 3.0, f"等满了整个宽限期({elapsed:.2f}s), 说明取消没生效"
    assert js.get(tid)["status"] == "cancelled"


def test_shutdown_wait_is_bounded(tmp_path):

    js = _store(tmp_path)

    def stubborn(ctx):
        time.sleep(1.5)
        return "done"

    js.submit("unittest", stubborn)
    time.sleep(0.1)
    t0 = time.monotonic()
    res = js.cancel_active_and_wait(timeout=0.3)
    elapsed = time.monotonic() - t0

    assert res["timed_out"] is True and res["pending"] == 1
    assert elapsed < 1.0, f"等待没有上限, 实际等了 {elapsed:.2f}s"


def test_shutdown_waits_for_futureless_job(tmp_path):
    '`create()` + 自起协程/线程跑的任务(kline.py、daily_pipeline._run_tracked)'
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)

    t0 = time.monotonic()
    res = js.cancel_active_and_wait(timeout=0.3)
    elapsed = time.monotonic() - t0

    assert js.is_cancelled(jid) is True, "无 future 的活跃任务没收到取消"
    assert res["pending"] == 1, f"任务还没退出却报成已退出: {res}"
    assert elapsed < 1.0, f"等待没有上限, 实际 {elapsed:.2f}s"


def test_shutdown_tasks_cancels_before_pool_shutdown(monkeypatch):
    """组合根调的是 `shutdown_tasks`: 顺序必须"先取消再关池" —— 反过来等于没取消。"""
    order: list[tuple] = []

    class _FakeStore:
        def cancel_active_and_wait(self, timeout):
            order.append(("cancel", timeout))
            return {"cancelled": 1, "pending": 0, "timed_out": False}

    class _FakePool:
        def shutdown(self, **kw):
            order.append(("shutdown", kw))

    monkeypatch.setattr(pj, "job_store", _FakeStore())
    monkeypatch.setattr(pj, "_TASK_EXECUTOR", _FakePool())
    pj.shutdown_tasks(timeout=1.0)

    assert [o[0] for o in order] == ["cancel", "shutdown"]
    assert order[0][1] == 1.0
    assert order[1][1]["wait"] is False


def test_lifespan_uses_shutdown_tasks():
    """组合根不得退回裸 `_TASK_EXECUTOR.shutdown()` —— 那条路径等于不发取消。

    边界强制: 光提供 `shutdown_tasks` 没用, 得保证关闭路径真的经过它。
    """
    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")

    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "shutdown_tasks" in code, "lifespan 没接 shutdown_tasks"
    assert "_TASK_EXECUTOR" not in code, "仍在裸调线程池 shutdown(不发取消)"
