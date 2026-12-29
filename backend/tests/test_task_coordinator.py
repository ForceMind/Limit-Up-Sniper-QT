import sqlite3
import threading

import pytest

from app.services import control_store
from app.services import task_coordinator as tc


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    '每个用例一套干净的 control.sqlite3(连接缓存必须一并重置)'
    control_store.reset_connections_for_tests()
    monkeypatch.setattr(control_store, "_enabled", {})
    yield
    control_store.reset_connections_for_tests()


def test_slot_is_exclusive(tmp_path):
    assert tc.acquire_slot(tmp_path, "s1", "A") is True
    assert tc.acquire_slot(tmp_path, "s1", "B") is False
    assert tc.release_slot(tmp_path, "s1", "A") is True
    assert tc.acquire_slot(tmp_path, "s1", "B") is True


def test_release_only_by_holder(tmp_path):
    tc.acquire_slot(tmp_path, "s1", "A")
    assert tc.release_slot(tmp_path, "s1", "B") is False
    assert tc.slot_state(tmp_path, "s1")["holder"] == "A"


def test_stale_slot_can_be_taken_over(tmp_path):
    """持有方崩溃(心跳停更)后, 槽必须能被接管 —— 否则重任务永久卡死。"""
    tc.acquire_slot(tmp_path, "s1", "dead")
    c = control_store.get_conn(tmp_path)
    with control_store._lock:
        c.execute("UPDATE task_slots SET heartbeat_at=datetime('now','-200 seconds')")
        c.commit()
    assert tc.slot_state(tmp_path, "s1")["stale"] is True
    assert tc.acquire_slot(tmp_path, "s1", "alive") is True
    assert tc.slot_state(tmp_path, "s1")["holder"] == "alive"


def test_fresh_slot_cannot_be_taken_over(tmp_path):
    tc.acquire_slot(tmp_path, "s1", "A")
    assert tc.acquire_slot(tmp_path, "s1", "B") is False


def test_heartbeat_reports_loss_of_slot(tmp_path):
    """心跳返回 False = 槽已被别人接管, 调用方必须中止任务(否则双跑)。"""
    tc.acquire_slot(tmp_path, "s1", "A")
    assert tc.heartbeat_slot(tmp_path, "s1", "A") is True
    c = control_store.get_conn(tmp_path)
    with control_store._lock:
        c.execute("UPDATE task_slots SET holder='B'")
        c.commit()
    assert tc.heartbeat_slot(tmp_path, "s1", "A") is False


def test_concurrent_acquire_only_one_wins(tmp_path):
    """20 线程抢同一个槽, 有且只有一个拿到。"""
    tc.acquire_slot(tmp_path, "warm", "x")
    tc.release_slot(tmp_path, "warm", "x")
    won: list[str] = []
    lock = threading.Lock()

    def worker(i: int):
        if tc.acquire_slot(tmp_path, "hot", f"w{i}"):
            with lock:
                won.append(f"w{i}")

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(won) == 1, f"互斥失效: {won}"


def test_single_active_context_releases(tmp_path):
    with tc.single_active(tmp_path, "A") as got:
        assert got is True
        with tc.single_active(tmp_path, "B") as got2:
            assert got2 is False
    assert tc.slot_state(tmp_path, tc.GLOBAL_SINGLE_ACTIVE) is None


def test_submit_claim_finish_roundtrip(tmp_path):
    jid = tc.submit_job(tmp_path, "backtest", {"symbol": "600000"})
    assert jid
    assert tc.get_job(tmp_path, jid)["status"] == "pending"

    job = tc.claim_job(tmp_path, "worker:1")
    assert job["id"] == jid and job["params"]["symbol"] == "600000"
    assert tc.get_job(tmp_path, jid)["status"] == "running"

    assert tc.finish_job(tmp_path, jid, result={"rows": 3}) is True
    done = tc.get_job(tmp_path, jid)
    assert done["status"] == "done" and done["result"]["rows"] == 3


def test_claim_is_fifo(tmp_path):
    a = tc.submit_job(tmp_path, "t", {"n": 1})
    b = tc.submit_job(tmp_path, "t", {"n": 2})


    got = {tc.claim_job(tmp_path, "w")["id"], tc.claim_job(tmp_path, "w")["id"]}
    assert got == {a, b}
    assert tc.claim_job(tmp_path, "w") is None


def test_claim_is_exclusive_under_concurrency(tmp_path):
    '线程级并发: 10 个任务 × 20 个认领者, 每个任务只能被认领一次'
    ids = [tc.submit_job(tmp_path, "t", {"i": i}) for i in range(10)]
    claimed: list[str] = []
    lock = threading.Lock()

    def worker(w: int):
        while True:
            job = tc.claim_job(tmp_path, f"w{w}")
            if not job:
                return
            with lock:
                claimed.append(job["id"])

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert sorted(claimed) == sorted(ids), "有任务漏认领"
    assert len(claimed) == len(set(claimed)), f"同一任务被认领多次(双执行): {claimed}"


_CLAIMER_SRC = '''
import sys, time
sys.path.insert(0, {backend!r})
from app.services import task_coordinator as tc
dd = {dd!r}
got = []
t0 = time.time()
while time.time() - t0 < 10:
    j = tc.claim_job(dd, "proc-" + sys.argv[1])
    if j is None:
        if got:
            break
        time.sleep(0.01)          # 还没轮到自己, 稍等再抢
        continue
    got.append(j["id"])
print("\\n".join(got))
'''


def test_claim_exclusive_across_processes(tmp_path):
    '**跨进程棘轮**: 4 个真子进程(各自独立 sqlite 连接)抢 40 个任务,'
    import subprocess
    import sys
    from pathlib import Path

    ids = {tc.submit_job(tmp_path, "t", {"i": i}) for i in range(40)}
    backend = str(Path(__file__).resolve().parents[1])
    script = tmp_path / "claimer.py"
    script.write_text(_CLAIMER_SRC.format(backend=backend, dd=str(tmp_path)),
                      encoding="utf-8")

    procs = [subprocess.Popen([sys.executable, str(script), str(i)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for i in range(4)]
    claimed: list[str] = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0, f"子进程失败: {err[:400]}"
        claimed += [ln.strip() for ln in out.splitlines() if ln.strip()]

    assert len(claimed) == len(set(claimed)), (
        f"跨进程双认领(同一任务被两个进程执行): "
        f"{[x for x in claimed if claimed.count(x) > 1][:5]}")
    assert set(claimed) == ids, f"漏认领 {len(ids - set(claimed))} 个任务"


def test_claim_filters_by_type(tmp_path):
    tc.submit_job(tmp_path, "heavy", {})
    light = tc.submit_job(tmp_path, "light", {})
    got = tc.claim_job(tmp_path, "w", types=["light"])
    assert got["id"] == light


def test_finish_only_from_running(tmp_path):
    jid = tc.submit_job(tmp_path, "t", {})
    assert tc.finish_job(tmp_path, jid, result={}) is False
    tc.claim_job(tmp_path, "w")
    assert tc.finish_job(tmp_path, jid, result={}) is True
    assert tc.finish_job(tmp_path, jid, result={}) is False


def test_failed_job_records_error(tmp_path):
    jid = tc.submit_job(tmp_path, "t", {})
    tc.claim_job(tmp_path, "w")
    tc.finish_job(tmp_path, jid, error="上游超时")
    j = tc.get_job(tmp_path, jid)
    assert j["status"] == "failed" and "上游超时" in j["error"]


def test_reap_marks_failed_not_requeue(tmp_path):
    """卡死任务标 failed 而**不重排** —— 重排会在 worker 其实还活着时双执行。"""
    jid = tc.submit_job(tmp_path, "t", {})
    tc.claim_job(tmp_path, "w")
    c = control_store.get_conn(tmp_path)
    with control_store._lock:
        c.execute("UPDATE submitted_jobs SET started_at=datetime('now','-7200 seconds')")
        c.commit()
    assert tc.reap_stale_jobs(tmp_path, stale_seconds=3600) == 1
    j = tc.get_job(tmp_path, jid)
    assert j["status"] == "failed"
    assert "双执行" in j["error"]


def test_fail_closed_when_db_unavailable(tmp_path, monkeypatch):
    """库不可用时, 互斥必须当作"没拿到"(fail-open 等于把保险丝换铜丝)。"""

    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    assert tc.acquire_slot(tmp_path, "s", "A") is False
    assert tc.heartbeat_slot(tmp_path, "s", "A") is False
    assert tc.claim_job(tmp_path, "w") is None
    assert tc.submit_job(tmp_path, "t", {}) is None
    assert tc.list_jobs(tmp_path) == []


def test_exclusive_across_independent_connections(tmp_path):
    """用独立 sqlite 连接模拟另一个进程: 互斥必须仍然成立(WAL 跨进程)。"""
    tc.acquire_slot(tmp_path, "s1", "proc_a")

    other = sqlite3.connect(str(control_store.db_path(tmp_path)),
                            check_same_thread=False, timeout=5.0)
    other.execute("PRAGMA journal_mode=WAL")
    try:

        row = other.execute("SELECT holder FROM task_slots WHERE slot='s1'").fetchone()
        assert row[0] == "proc_a"
        with pytest.raises(sqlite3.IntegrityError):
            other.execute("INSERT INTO task_slots(slot,holder,acquired_at,heartbeat_at)"
                          " VALUES('s1','proc_b',datetime('now'),datetime('now'))")
    finally:
        other.close()


def test_mutation_claim_without_status_guard_double_executes(tmp_path):
    "变异: 认领的 UPDATE 去掉 `AND status='pending'` → 无守卫时可被认领两次"
    jid = tc.submit_job(tmp_path, "t", {})
    c = control_store.get_conn(tmp_path)

    hits = 0
    for w in ("w1", "w2"):
        with control_store._lock:
            cur = c.execute("UPDATE submitted_jobs SET status='running', holder=?"
                            " WHERE id=?", (w, jid))
            c.commit()
        hits += cur.rowcount
    assert hits == 2, "变异版本竟然没双执行, 说明本测试没测到点子上"


    with control_store._lock:
        c.execute("UPDATE submitted_jobs SET status='pending', holder=NULL WHERE id=?",
                  (jid,))
        c.commit()
    assert tc.claim_job(tmp_path, "w1") is not None
    assert tc.claim_job(tmp_path, "w2") is None


def test_mutation_no_stale_check_would_steal_live_slot(tmp_path):
    """变异: 接管时不判心跳新鲜度 → 活着的持有方会被抢走槽(重任务双跑)。"""
    tc.acquire_slot(tmp_path, "s1", "alive")
    c = control_store.get_conn(tmp_path)
    with control_store._lock:
        cur = c.execute("UPDATE task_slots SET holder='thief' WHERE slot=?", ("s1",))
        c.commit()
    assert cur.rowcount == 1, "无条件 UPDATE 竟没抢到, 测试构造有问题"
