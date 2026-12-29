from __future__ import annotations

import types

import pytest

from app.api import pipeline as pipeline_api
from app.services import alert_store, control_store, job_runner
from app.services import task_coordinator as tc


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    control_store.reset_connections_for_tests()


    monkeypatch.setattr(control_store, "_enabled", {})
    monkeypatch.delenv("APP_ROLE", raising=False)


    job_runner._reset_maintenance_clock_for_tests()
    job_runner._stop.clear()
    yield
    job_runner._stop.set()
    control_store.reset_connections_for_tests()


def _request(tmp_path):
    store = types.SimpleNamespace(data_dir=tmp_path)
    repo = types.SimpleNamespace(store=store)
    return types.SimpleNamespace(app=types.SimpleNamespace(
        state=types.SimpleNamespace(repo=repo, capabilities=None)))


def test_submitted_job_is_queryable_end_to_end(tmp_path, monkeypatch):
    """api 角色提交 → 拿 job_id → 用队列查询端点查到它, 且状态如实。"""
    monkeypatch.setenv("APP_ROLE", "api")
    out = job_runner.submit_or_run(
        _request(tmp_path), "sync_daily", {"symbols": ["600000"]}, lambda: None)
    jid = out["job_id"]

    got = pipeline_api.get_queue_job(_request(tmp_path), jid)
    assert got["id"] == jid
    assert got["type"] == "sync_daily"
    assert got["status"] == "pending"
    assert got["store"] == "submitted_jobs", "返回体必须说清是哪套台账答的"


def test_queue_job_reflects_terminal_state(tmp_path, monkeypatch):
    """执行完之后, 同一个端点必须能看到终态与结果(不是永远 pending)。"""
    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily",
                        lambda app_state, params: {"rows_written": 42})
    jid = tc.submit_job(tmp_path, "sync_daily", {})
    job_runner.run_once(tmp_path, None)

    got = pipeline_api.get_queue_job(_request(tmp_path), jid)
    assert got["status"] == "done"
    assert got["result"]["rows_written"] == 42


def test_queue_job_unknown_id_is_404(tmp_path):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        pipeline_api.get_queue_job(_request(tmp_path), "0" * 16)
    assert e.value.status_code == 404


def test_queue_list_endpoint_lists_submitted_jobs(tmp_path):
    tc.submit_job(tmp_path, "sync_daily", {})
    tc.submit_job(tmp_path, "sync_etf_daily", {})
    out = pipeline_api.list_queue_jobs(_request(tmp_path))
    assert out["store"] == "submitted_jobs"
    assert {j["type"] for j in out["jobs"]} == {"sync_daily", "sync_etf_daily"}


def test_two_ledgers_do_not_answer_for_each_other(tmp_path, monkeypatch):
    """两套台账的 id 命名空间不同, 端点绝不能互相顶包。

    这是"看起来查到了、其实查的是另一套系统"那种更隐蔽的 bug 的棘轮:
    JSON 台账的 id 拿去问队列端点必须 404, 反之亦然。
    """
    from fastapi import HTTPException

    from app.services.pipeline_jobs import JobStore
    monkeypatch.setenv("APP_ROLE", "api")
    queue_id = job_runner.submit_or_run(
        _request(tmp_path), "sync_daily", {}, lambda: None)["job_id"]

    store = JobStore(max_jobs=50, store_dir=tmp_path / "job_store")
    json_id, _ = store.create(task_type="pipeline")

    assert store.get(queue_id) is None, "JSON 台账不该认得队列的 id"
    with pytest.raises(HTTPException) as e:
        pipeline_api.get_queue_job(_request(tmp_path), json_id)
    assert e.value.status_code == 404, "队列端点不该认得 JSON 台账的 id"


def test_submit_note_points_at_a_real_endpoint(tmp_path, monkeypatch):
    '提示语里的地址必须是真路由'
    monkeypatch.setenv("APP_ROLE", "api")
    note = job_runner.submit_or_run(
        _request(tmp_path), "sync_daily", {}, lambda: None)["note"]

    registered = {r.path for r in pipeline_api.router.routes}
    assert "/api/pipeline/queue/jobs/{job_id}" in registered
    assert "/api/pipeline/queue/jobs" in registered
    assert "/api/pipeline/queue/jobs/" in note, f"提示语没给出真实查询地址: {note}"


def _break_finish(monkeypatch):
    '让 finish_job 的写库动作失败, 模拟"业务跑完了但终态落不了地"'
    real_tx = tc._tx

    from contextlib import contextmanager

    @contextmanager
    def _bad_tx(data_dir, *, immediate: bool = True):
        import sqlite3
        raise sqlite3.OperationalError("disk I/O error")
        yield  # pragma: no cover - 让本函数成为生成器, 永远走不到

    def _patched(data_dir, *, immediate=True):
        import inspect
        caller = inspect.currentframe().f_back.f_code.co_name
        if caller == "finish_job":
            return _bad_tx(data_dir, immediate=immediate)
        return real_tx(data_dir, immediate=immediate)

    monkeypatch.setattr(tc, "_tx", _patched)
    monkeypatch.setattr(job_runner, "_FINISH_RETRY_SLEEP_S", 0.0)


def test_finish_job_raises_on_db_error_not_silent_false(tmp_path, monkeypatch):
    '数据库层面失败必须抛, 不能和"影响行数为0"混成同一个 False'
    jid = tc.submit_job(tmp_path, "t", {})
    tc.claim_job(tmp_path, "w")
    _break_finish(monkeypatch)
    with pytest.raises(tc.JobFinishError):
        tc.finish_job(tmp_path, jid, result={"rows": 1})


def test_finish_job_raises_when_db_is_unavailable(tmp_path, monkeypatch):
    '库整个连不上(get_conn 返回 None)也是"落没落地未知", 同样不能压成 False'
    jid = tc.submit_job(tmp_path, "t", {})
    tc.claim_job(tmp_path, "w")
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    with pytest.raises(tc.JobFinishError):
        tc.finish_job(tmp_path, jid, result={"rows": 1})


def test_finish_job_still_returns_false_when_row_not_running(tmp_path):
    """行不在 running(未认领/已终态)仍是 False, 不是异常 —— 语义不得漂移。"""
    jid = tc.submit_job(tmp_path, "t", {})
    assert tc.finish_job(tmp_path, jid, result={}) is False
    tc.claim_job(tmp_path, "w")
    assert tc.finish_job(tmp_path, jid, result={}) is True
    assert tc.finish_job(tmp_path, jid, result={}) is False


def test_run_once_does_not_claim_done_when_state_unpersisted(tmp_path, monkeypatch):
    '核心断言: 终态没落地时, run_once 不许回报 done'
    ran = []
    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily",
                        lambda app_state, params: ran.append(1) or {"rows_written": 7})
    jid = tc.submit_job(tmp_path, "sync_daily", {})
    _break_finish(monkeypatch)

    res = job_runner.run_once(tmp_path, None)

    assert ran == [1], "业务确实跑了(前提成立)"
    assert res["status"] != "done", f"终态没落地却回报 done: {res}"
    assert res["status"] == "finish_unconfirmed"
    assert res["persisted"] is False
    assert res["result"] == {"rows_written": 7}, "业务结果要留在回报里供人工补录"


    assert tc.get_job(tmp_path, jid)["status"] == "running"


def test_unpersisted_finish_does_not_rerun_business_task(tmp_path, monkeypatch):
    """终态落不了地**不得**重跑业务(重复执行有真实副作用: 重复写 parquet)。"""
    ran = []
    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily",
                        lambda app_state, params: ran.append(1) or {"n": 1})
    tc.submit_job(tmp_path, "sync_daily", {})
    _break_finish(monkeypatch)

    job_runner.run_once(tmp_path, None)
    assert ran == [1]

    assert job_runner.run_once(tmp_path, None) is None
    assert ran == [1], "业务任务被重跑了(副作用会翻倍)"


def test_unpersisted_finish_raises_an_alert(tmp_path, monkeypatch):
    """静默回退就是撒谎: 落不了地必须留下告警, 不能只在返回值里悄悄标一下。"""
    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily",
                        lambda app_state, params: {"n": 1})
    tc.submit_job(tmp_path, "sync_daily", {})
    _break_finish(monkeypatch)

    job_runner.run_once(tmp_path, None)


    events = alert_store.list_recent(tmp_path, days=1, limit=50)
    hits = [e for e in events if "job_finish_unpersisted" in str(e.get("rule_id", ""))]
    assert hits, f"终态落不了地却没有任何告警: {events}"
    assert hits[0]["level"] == "error"


def test_finish_persist_is_retried_before_giving_up(tmp_path, monkeypatch):
    """先重试**状态提交本身**(不是重跑业务): 一次抖动不该直接判死。"""
    calls = []
    real_finish = tc.finish_job

    def _flaky(data_dir, job_id, *, result=None, error=""):
        calls.append(1)
        if len(calls) < 2:
            raise tc.JobFinishError("模拟一次写库抖动")
        return real_finish(data_dir, job_id, result=result, error=error)

    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily",
                        lambda app_state, params: {"n": 5})
    monkeypatch.setattr(tc, "finish_job", _flaky)
    monkeypatch.setattr(job_runner, "_FINISH_RETRY_SLEEP_S", 0.0)
    jid = tc.submit_job(tmp_path, "sync_daily", {})

    res = job_runner.run_once(tmp_path, None)
    assert len(calls) >= 2, "只试了一次就放弃"
    assert res["status"] == "done"
    assert tc.get_job(tmp_path, jid)["status"] == "done"


def test_handler_failure_path_also_reports_unpersisted(tmp_path, monkeypatch):
    """失败分支同样不许谎报: 业务失败 + 终态写不进去 = finish_unconfirmed。"""
    def _boom(app_state, params):
        raise ValueError("上游炸了")

    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily", _boom)
    tc.submit_job(tmp_path, "sync_daily", {})
    _break_finish(monkeypatch)

    res = job_runner.run_once(tmp_path, None)
    assert res["status"] == "finish_unconfirmed"
    assert res["persisted"] is False
    assert "上游炸了" in res["error"]


def test_rejected_finish_is_also_surfaced(tmp_path, monkeypatch):
    """"库拒绝了这次终态写入"(行已被 reap 成 failed)也要如实回报, 不是 done。"""
    def _handler(app_state, params):

        c = control_store.get_conn(tmp_path)
        with control_store._lock:
            c.execute("UPDATE submitted_jobs SET status='failed'")
            c.commit()
        return {"n": 1}

    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily", _handler)
    monkeypatch.setattr(job_runner, "_FINISH_RETRY_SLEEP_S", 0.0)
    tc.submit_job(tmp_path, "sync_daily", {})

    res = job_runner.run_once(tmp_path, None)
    assert res["status"] == "finish_unconfirmed"
    assert res["persisted"] is False
    assert res["reason"] == "rejected"


def test_maintenance_tick_reaps_stale_jobs(tmp_path):
    """卡死的 running 行(缺口二的产物)最终必须被回收成 failed。"""
    jid = tc.submit_job(tmp_path, "t", {})
    tc.claim_job(tmp_path, "w")
    c = control_store.get_conn(tmp_path)
    with control_store._lock:
        c.execute("UPDATE submitted_jobs SET started_at=datetime('now','-99999 seconds')")
        c.commit()

    assert job_runner.maintenance_tick(tmp_path, force=True) == 1
    assert tc.get_job(tmp_path, jid)["status"] == "failed"


def test_maintenance_tick_is_throttled(tmp_path, monkeypatch):
    """巡检不能每轮空转都打一次库(轮询间隔 1s, 那是每秒一次写事务)。

    **首次必须真巡检**: worker 刚起来正是上一条命留下的孤儿最多的时候, 让它先
    白等 5 分钟没有道理。节流只约束"起来之后"的每一圈。
    """
    calls = []
    monkeypatch.setattr(tc, "reap_stale_jobs", lambda dd, stale_seconds=0: calls.append(1) or 0)

    job_runner.maintenance_tick(tmp_path)
    assert calls == [1], "启动后第一圈就该巡检一次(回收上次进程留下的孤儿)"

    for _ in range(5):
        job_runner.maintenance_tick(tmp_path)
    assert calls == [1], "节流失效, 每轮都在打库"

    monkeypatch.setattr(job_runner, "_REAP_INTERVAL_S", 0.0)
    job_runner.maintenance_tick(tmp_path)
    assert calls == [1, 1], "到点了却没巡检"


def test_runner_loop_calls_maintenance_tick(tmp_path, monkeypatch):
    """接入棘轮: 常驻执行循环每一圈都必须走一次巡检。

    这是"reap 只存在于测试里"这个缺口的直接棘轮 —— 把 _loop 里那一行删掉,
    本用例立刻红。
    """
    seen = []
    monkeypatch.setattr(job_runner, "maintenance_tick",
                        lambda dd, force=False: seen.append(dd) or 0)
    monkeypatch.setattr(job_runner, "run_once", lambda dd, st: None)
    monkeypatch.setattr(job_runner, "_POLL_SECONDS", 0.0)

    job_runner._stop.clear()

    import threading
    t = threading.Thread(target=job_runner._loop, args=(tmp_path, None), daemon=True)
    t.start()
    try:
        for _ in range(200):
            if seen:
                break
            import time
            time.sleep(0.01)
    finally:
        job_runner.stop(timeout=2)
    assert seen, "执行循环从不巡检 —— 卡死任务永远回收不了"
    assert seen[0] == tmp_path


def test_maintenance_only_runs_in_background_roles(tmp_path, monkeypatch):
    """纯 api 角色不起执行循环, 也就不会巡检(与仓里其余后台副作用同一个门控)。"""
    monkeypatch.setenv("APP_ROLE", "api")
    assert job_runner.start(tmp_path, None) is False
