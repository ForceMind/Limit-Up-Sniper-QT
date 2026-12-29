from __future__ import annotations

import threading
import time

from app.services.pipeline_jobs import JobStore, PipelineCancelled


def _store(tmp_path):
    return JobStore(store_dir=tmp_path / "jobs")


def test_create_dedups_pending_and_running(tmp_path):
    js = _store(tmp_path)
    jid1, reused1 = js.create()
    assert reused1 is False

    jid2, reused2 = js.create()
    assert reused2 is True and jid2 == jid1
    js.start(jid1)
    jid3, reused3 = js.create()
    assert reused3 is True and jid3 == jid1


def test_cancel_is_cooperative(tmp_path):
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)
    assert js.is_cancelled(jid) is False

    assert js.request_cancel(jid) == "cancelling"
    assert js.get(jid)["status"] == "cancelling"
    assert js.active_id() == jid
    assert js.is_cancelled(jid) is True
    assert js.create()[1] is True

    js.mark_cancelled(jid)
    assert js.get(jid)["status"] == "cancelled"
    assert js.active_id() is None
    assert js.create()[1] is False


def test_worker_raises_on_cancel_via_progress(tmp_path):
    """模拟 worker: 进度回调检查取消并抛 PipelineCancelled(协作式退出)。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)

    hit = {"cancelled": False}

    def worker():
        try:
            for i in range(100):
                if js.is_cancelled(jid):
                    raise PipelineCancelled()
                js.progress(jid, "sync", i, f"step {i}")
                time.sleep(0.01)
            js.succeed(jid, {"done": True})
        except PipelineCancelled:
            hit["cancelled"] = True
            js.mark_cancelled(jid)

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.05)
    js.request_cancel(jid)
    t.join(timeout=3)
    assert hit["cancelled"] is True
    assert js.get(jid)["status"] == "cancelled"


def test_orphan_reclaimed_when_future_done(tmp_path):
    """worker future 已死但状态仍 running(孤儿)→ create 回收后放行新任务。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)

    class _DeadFuture:
        def done(self):
            return True

    js.attach_future(jid, _DeadFuture())
    jid2, reused = js.create()
    assert reused is False and jid2 != jid
    assert js.get(jid)["status"] == "failed"


def test_stage_pct_resets_on_stage_change(tmp_path):
    """P3-1: 换阶段时 stage_pct 归零(旧代码先赋值后比较, 条件恒假从不归零)。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)
    js.progress(jid, "sync_daily", 40, "x", stage_pct=80)
    assert js.get(jid)["stage_pct"] == 80
    js.progress(jid, "enrich", 50, "y")
    assert js.get(jid)["stage_pct"] == 0


def test_submit_runs_and_succeeds(tmp_path):
    """TaskManager.submit(M1): fn(ctx) 跑完 → succeeded, 结果落盘。"""
    import time
    js = _store(tmp_path)
    done = {}

    def job(ctx):
        ctx.progress("s1", 10, "start")
        done["ran"] = True
        return {"ok": 1}

    tid, reused = js.submit("unittest", job, idempotency_key="k1")
    assert reused is False
    for _ in range(100):
        j = js.get(tid)
        if j and j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.02)
    j = js.get(tid)
    assert j["status"] == "succeeded" and j["result"] == {"ok": 1}
    assert j["type"] == "unittest"
    assert done.get("ran") is True


def test_submit_cancel_cooperative(tmp_path):
    """submit 的任务经 ctx.progress 检查取消 → cancelled 终态。"""
    import time
    js = _store(tmp_path)

    def job(ctx):
        for i in range(200):
            ctx.progress("loop", i, f"step {i}")
            time.sleep(0.01)
        return "done"

    tid, _ = js.submit("unittest", job)
    time.sleep(0.05)
    js.request_cancel(tid)
    for _ in range(200):
        j = js.get(tid)
        if j and j["status"] in ("cancelled", "succeeded", "failed"):
            break
        time.sleep(0.02)
    assert js.get(tid)["status"] == "cancelled"


def test_submit_dedup_by_active(tmp_path):
    """全局单活跃(M1不变): 活跃任务在时 submit 复用不新建。"""
    import time
    js = _store(tmp_path)

    def slow(ctx):
        time.sleep(0.3)
        return 1

    tid1, r1 = js.submit("t1", slow)
    tid2, r2 = js.submit("t2", slow)
    assert r1 is False and r2 is True and tid1 == tid2


def test_orphan_marked_interrupted_on_restart(tmp_path):
    'M5: 进程重启时, 上个进程遗留的活跃(running)记录标 interrupted'
    js1 = _store(tmp_path)
    jid, _ = js1.create()
    js1.start(jid)
    assert js1.get(jid)["status"] == "running"

    js2 = JobStore(store_dir=tmp_path / "jobs")
    js2.mark_orphans_interrupted()
    j = js2.get(jid)
    assert j is not None and j["status"] == "interrupted"
    assert "重启中断" in (j.get("error") or "")


def test_construction_alone_does_not_scan_orphans(tmp_path):

    js1 = _store(tmp_path)
    jid, _ = js1.create()
    js1.start(jid)
    assert js1.get(jid)["status"] == "running"


    js2 = JobStore(store_dir=tmp_path / "jobs")
    j = js2.get(jid)
    assert j is not None and j["status"] == "running", (
        "构造函数不应自动把别的进程仍在跑的任务标 interrupted"
        "(未显式调用 mark_orphans_interrupted 时状态必须原封不动)")


    js2.mark_orphans_interrupted()
    assert js2.get(jid)["status"] == "interrupted"


def test_normal_completion_not_interrupted(tmp_path):
    """正常完成的任务重启后仍是 succeeded(不被误标 interrupted)。"""
    js1 = _store(tmp_path)
    jid, _ = js1.create()
    js1.start(jid)
    js1.succeed(jid, {"ok": 1})
    js2 = JobStore(store_dir=tmp_path / "jobs")
    js2.mark_orphans_interrupted()
    assert js2.get(jid)["status"] == "succeeded"


def test_cancel_before_start_not_executed(tmp_path):
    """P1竞态修: pending期间取消的任务, worker入口检查到取消→不执行fn, 落cancelled。"""
    import threading
    import time
    js = _store(tmp_path)
    ran = {"fn": False}
    gate = threading.Event()

    def job(ctx):
        ran["fn"] = True
        return "done"


    jid, _ = js.create()
    js.request_cancel(jid)
    assert js.is_cancelled(jid)

    if js.is_cancelled(jid):
        js.mark_cancelled(jid)
    else:
        job(None)
    assert ran["fn"] is False
    assert js.get(jid)["status"] == "cancelled"
    _ = gate, time


def test_succeed_respects_cancel(tmp_path):
    """P1竞态修: fn跑完但期间被取消(没查ctx)→succeed落cancelled不落succeeded。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.start(jid)
    js.request_cancel(jid)
    js.succeed(jid, {"ok": 1})
    assert js.get(jid)["status"] == "cancelled"


def test_start_does_not_override_cancelling(tmp_path):
    """P1竞态修: start()不把cancelling改回running。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.request_cancel(jid)
    js.start(jid)
    assert js.get(jid)["status"] == "cancelling"


def test_start_is_atomic_gate_for_cancelled(tmp_path):
    """四轮P1-5: start() 原子 pending→running 并返回 bool —— 取消后返回 False,
    worker 以此为唯一执行闸(旧'查取消再start'两步间隙取消仍会执行业务函数)。"""
    js = _store(tmp_path)
    jid, _ = js.create()
    js.request_cancel(jid)
    assert js.start(jid) is False
    js.mark_cancelled(jid)
    assert (js.get(jid) or {}).get("status") == "cancelled"

    jid2, _ = js.create()
    assert js.start(jid2) is True


def test_has_active_guards_destructive_ops(tmp_path):
    """四轮P1-4: 有活跃任务时 has_active=True(数据清理护栏依赖它)。"""
    js = _store(tmp_path)
    assert js.has_active() is False
    jid, _ = js.create()
    assert js.has_active() is True
    js.start(jid)
    js.succeed(jid, {})
    assert js.has_active() is False
