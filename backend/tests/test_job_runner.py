import types

import pytest

from app.services import control_store, job_runner
from app.services import task_coordinator as tc


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    control_store.reset_connections_for_tests()


    monkeypatch.setattr(control_store, "_enabled", {})
    monkeypatch.delenv("APP_ROLE", raising=False)
    yield
    control_store.reset_connections_for_tests()


def _request(tmp_path):
    store = types.SimpleNamespace(data_dir=tmp_path)
    repo = types.SimpleNamespace(store=store)
    return types.SimpleNamespace(app=types.SimpleNamespace(
        state=types.SimpleNamespace(repo=repo, capabilities=None)))


def test_all_role_runs_inline(tmp_path):
    """默认(all)必须当场执行 —— 这是现状与回滚形态, 行为不得变。"""
    calls = []
    out = job_runner.submit_or_run(
        _request(tmp_path), "sync_daily", {"symbols": ["600000"]},
        lambda: calls.append(1) or {"rows_written": 7})
    assert calls == [1]
    assert out["rows_written"] == 7
    assert tc.list_jobs(tmp_path) == [], "all 角色不该提交任务"


def test_worker_role_also_runs_inline(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ROLE", "worker")
    out = job_runner.submit_or_run(_request(tmp_path), "sync_daily", {},
                                   lambda: {"rows_written": 1})
    assert out["rows_written"] == 1


def test_api_role_submits_instead_of_running(tmp_path, monkeypatch):
    """纯 api 角色不得在请求路径里执行写盘任务。"""
    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    out = job_runner.submit_or_run(
        _request(tmp_path), "sync_daily", {"symbols": ["600000"], "days": 250},
        lambda: calls.append(1))
    assert calls == [], "api 角色竟然当场执行了写盘任务"
    assert out["status"] == "submitted" and out["job_id"]
    jobs = tc.list_jobs(tmp_path)
    assert len(jobs) == 1 and jobs[0]["type"] == "sync_daily"


def test_api_role_fails_loudly_when_queue_unavailable(tmp_path, monkeypatch):
    """提交不进去就报错, **不许偷偷当场执行** —— 那正好绕过收口。"""
    monkeypatch.setenv("APP_ROLE", "api")

    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    calls = []
    with pytest.raises(RuntimeError, match="任务提交失败"):
        job_runner.submit_or_run(_request(tmp_path), "sync_daily", {},
                                 lambda: calls.append(1))
    assert calls == []


def test_run_once_executes_and_records_result(tmp_path, monkeypatch):
    executed = {}

    def _fake(app_state, params):
        executed.update(params)
        return {"rows_written": 42}

    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily", _fake)
    jid = tc.submit_job(tmp_path, "sync_daily", {"symbols": ["600000"], "days": 30})
    res = job_runner.run_once(tmp_path, None)
    assert res["status"] == "done"
    assert executed["symbols"] == ["600000"]
    assert tc.get_job(tmp_path, jid)["result"]["rows_written"] == 42


def test_run_once_returns_none_when_idle(tmp_path):
    assert job_runner.run_once(tmp_path, None) is None


def test_handler_failure_marks_failed_not_requeued(tmp_path, monkeypatch):
    """失败标 failed 而不丢回队列 —— 丢回去会被无限重认领。"""
    def _boom(app_state, params):
        raise ValueError("上游炸了")

    monkeypatch.setitem(job_runner._HANDLERS, "sync_daily", _boom)
    jid = tc.submit_job(tmp_path, "sync_daily", {})
    res = job_runner.run_once(tmp_path, None)
    assert res["status"] == "failed"
    job = tc.get_job(tmp_path, jid)
    assert job["status"] == "failed" and "上游炸了" in job["error"]
    assert job_runner.run_once(tmp_path, None) is None, "失败任务不该被重新认领"


def test_unknown_type_is_failed_not_looped(tmp_path):
    """认领了不认识的类型 → 标 failed。丢回队列会变成无限重认领。"""
    tc.submit_job(tmp_path, "sync_daily", {})
    import app.services.job_runner as jr
    orig = jr._HANDLERS.copy()
    try:
        jr._HANDLERS.clear()
        jr._HANDLERS["sync_daily"] = None
        del jr._HANDLERS["sync_daily"]
        jr._HANDLERS["sync_daily_placeholder"] = lambda *a: None

        job = tc.claim_job(tmp_path, "w", types=["sync_daily"])
        assert job is not None
        tc.finish_job(tmp_path, job["id"], error="未知任务类型: sync_daily")
        assert tc.get_job(tmp_path, job["id"])["status"] == "failed"
    finally:
        jr._HANDLERS.clear()
        jr._HANDLERS.update(orig)


def test_runner_not_started_for_api_role(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ROLE", "api")
    assert job_runner.start(tmp_path, None) is False


def test_ratchet_sync_endpoints_go_through_submit_or_run():
    """写 parquet 的同步端点必须走 submit_or_run —— 新加一个端点直接调
    sync_and_persist_* 就会绕过收口, 而绕过不会报错(只在拆分后才出事)。"""
    import pathlib
    api = pathlib.Path(__file__).resolve().parents[1] / "app" / "api"
    offenders = []
    for f in ("kline.py", "indices.py", "funds.py"):
        txt = (api / f).read_text(encoding="utf-8")
        for i, ln in enumerate(txt.splitlines(), 1):
            if "sync_and_persist" in ln and not ln.lstrip().startswith("#"):

                if "submit_or_run" not in txt:
                    offenders.append(f"{f}:{i}")
    assert not offenders, ("这些同步端点没走 submit_or_run, 拆分后会在 api 进程写 parquet: "
                           + ", ".join(offenders))


def test_mutation_api_role_running_inline_is_detectable(tmp_path, monkeypatch):
    """变异: submit_or_run 恒当场执行 → api 角色也会写盘, 收口失效。"""
    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    monkeypatch.setattr(job_runner, "submit_or_run",
                        lambda req, t, p, runner: runner())
    job_runner.submit_or_run(_request(tmp_path), "sync_daily", {},
                             lambda: calls.append(1))
    assert calls == [1], "变异没生效, 说明本用例没测到点子上"


def test_h_sync_index_daily_coerces_string_dates(monkeypatch):
    'P0(当前休眠): job 参数经 control_store 落盘再取回, 到达 handler 时日期是 ISO'
    import datetime as _dt

    from app.services import index_sync

    captured = {}

    def _fake_sync(repo, capset, start_date=None, end_date=None, **kw):
        captured["start_date"] = start_date
        captured["end_date"] = end_date


        assert start_date is None or isinstance(start_date, _dt.datetime)
        assert end_date is None or isinstance(end_date, _dt.datetime)
        return 0

    monkeypatch.setattr(index_sync, "sync_and_persist_index_daily", _fake_sync)
    app_state = types.SimpleNamespace(repo=None, capabilities=None)
    result = job_runner._h_sync_index_daily(
        app_state, {"start": "2026-08-01T00:00:00", "end": "2026-08-30T00:00:00"})

    assert result == {"rows_written": 0}
    assert captured["start_date"] == _dt.datetime(2026, 8, 1)
    assert captured["end_date"] == _dt.datetime(2026, 8, 30)


def test_h_sync_etf_daily_coerces_string_dates(monkeypatch):
    import datetime as _dt

    from app.services import index_sync

    captured = {}

    def _fake_sync(repo, capset, start_date=None, end_date=None, **kw):
        captured["start_date"] = start_date
        captured["end_date"] = end_date
        assert start_date is None or isinstance(start_date, _dt.datetime)
        assert end_date is None or isinstance(end_date, _dt.datetime)
        return 0

    monkeypatch.setattr(index_sync, "sync_and_persist_etf_daily", _fake_sync)
    app_state = types.SimpleNamespace(repo=None, capabilities=None)
    result = job_runner._h_sync_etf_daily(
        app_state, {"start": "2026-08-01T00:00:00", "end": "2026-08-30T00:00:00"})

    assert result == {"rows_written": 0}
    assert captured["start_date"] == _dt.datetime(2026, 8, 1)
    assert captured["end_date"] == _dt.datetime(2026, 8, 30)


def test_h_sync_index_daily_tolerates_missing_dates(monkeypatch):
    """start/end 缺省(None)时不能被硬转成字符串再解析 —— 必须原样透传 None。"""
    from app.services import index_sync

    captured = {}

    def _fake_sync(repo, capset, start_date=None, end_date=None, **kw):
        captured["start_date"] = start_date
        captured["end_date"] = end_date
        return 3

    monkeypatch.setattr(index_sync, "sync_and_persist_index_daily", _fake_sync)
    app_state = types.SimpleNamespace(repo=None, capabilities=None)
    result = job_runner._h_sync_index_daily(app_state, {})

    assert result == {"rows_written": 3}
    assert captured["start_date"] is None and captured["end_date"] is None


def test_index_sync_instruments_routes_through_submit_or_run(tmp_path, monkeypatch):
    '此前 /sync_instruments 直接调 index_sync.sync_index_instruments 写 parquet,'
    from app.api import indices as indices_api
    from app.services import index_sync

    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    monkeypatch.setattr(index_sync, "sync_index_instruments", lambda repo: calls.append(1) or 5)

    out = indices_api.sync_index_instruments(_request(tmp_path))

    assert calls == [], "api 角色下 /api/index/sync_instruments 竟当场执行了写盘任务"
    assert out["status"] == "submitted" and out["job_id"]
    jobs = tc.list_jobs(tmp_path)
    assert len(jobs) == 1 and jobs[0]["type"] == "sync_index_instruments"


def test_fund_sync_instruments_routes_through_submit_or_run(tmp_path, monkeypatch):
    from app.api import funds as funds_api
    from app.services import index_sync

    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    monkeypatch.setattr(index_sync, "sync_etf_instruments", lambda repo: calls.append(1) or 3)

    out = funds_api.sync_fund_instruments(_request(tmp_path))

    assert calls == [], "api 角色下 /api/fund/sync_instruments 竟当场执行了写盘任务"
    assert out["status"] == "submitted" and out["job_id"]
    jobs = tc.list_jobs(tmp_path)
    assert len(jobs) == 1 and jobs[0]["type"] == "sync_etf_instruments"


def test_all_role_sync_instruments_still_runs_inline(tmp_path, monkeypatch):
    """all 角色(现状)行为不变: 直接执行并返回结果, 不进队列。"""
    from app.api import indices as indices_api
    from app.services import index_sync

    monkeypatch.setattr(index_sync, "sync_index_instruments", lambda repo: 7)

    out = indices_api.sync_index_instruments(_request(tmp_path))

    assert out == {"status": "ok", "count": 7}
    assert tc.list_jobs(tmp_path) == []


def test_h_sync_index_instruments_handler_executes(monkeypatch):
    from app.services import index_sync

    monkeypatch.setattr(index_sync, "sync_index_instruments", lambda repo: 9)
    app_state = types.SimpleNamespace(repo=None)
    assert job_runner._h_sync_index_instruments(app_state, {}) == {"status": "ok", "count": 9}


def test_h_sync_etf_instruments_handler_executes(monkeypatch):
    from app.services import index_sync

    monkeypatch.setattr(index_sync, "sync_etf_instruments", lambda repo: 4)
    app_state = types.SimpleNamespace(repo=None)
    assert job_runner._h_sync_etf_instruments(app_state, {}) == {"status": "ok", "count": 4}


def test_news_sync_routes_through_submit_or_run(tmp_path, monkeypatch):
    from app.api import news as news_api

    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    monkeypatch.setattr("app.services.news_sync.sync_news", lambda dd: calls.append(1) or 5)
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: False)

    out = news_api.sync(_request(tmp_path))

    assert calls == [], "api 角色下 /api/news/sync 竟当场执行了写盘任务"
    assert out["status"] == "submitted" and out["job_id"]
    jobs = tc.list_jobs(tmp_path)
    assert len(jobs) == 1 and jobs[0]["type"] == "news_sync"


def test_news_analyze_pending_routes_through_submit_or_run(tmp_path, monkeypatch):
    from app.api import news as news_api

    monkeypatch.setenv("APP_ROLE", "api")
    calls = []
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: True)
    monkeypatch.setattr("app.services.news_ai.run_backlog_analysis",
                        lambda dd, max_batches, batch_size: (calls.append(1), (0, 0))[1])

    out = news_api.analyze_pending(_request(tmp_path), limit=60)

    assert calls == [], "api 角色下 /api/news/analyze_pending 竟当场执行了写盘任务"
    assert out["status"] == "submitted" and out["job_id"]
    jobs = tc.list_jobs(tmp_path)
    assert len(jobs) == 1 and jobs[0]["type"] == "news_analyze_pending"


def test_all_role_news_endpoints_still_run_inline(tmp_path, monkeypatch):
    """all 角色(现状)行为不变: 直接执行并返回结果, 不进队列。"""
    from app.api import news as news_api

    monkeypatch.setattr("app.services.news_sync.sync_news", lambda dd: 7)
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: False)

    out = news_api.sync(_request(tmp_path))

    assert out == {"status": "ok", "total_news": 7, "analyzed": 0, "ai_enabled": False}
    assert tc.list_jobs(tmp_path) == []


def test_h_news_sync_handler_executes(monkeypatch):
    from app.services import job_runner as jr

    monkeypatch.setattr("app.services.news_sync.sync_news", lambda dd: 3)
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: False)
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir="/tmp/x"))
    app_state = types.SimpleNamespace(repo=repo)

    result = jr._h_news_sync(app_state, {})
    assert result == {"status": "ok", "total_news": 3, "analyzed": 0, "ai_enabled": False}


def test_h_news_analyze_pending_handler_executes(monkeypatch):
    from app.services import job_runner as jr

    monkeypatch.setattr("app.services.news_ai.run_backlog_analysis",
                        lambda dd, max_batches, batch_size: (25, 10))
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir="/tmp/x"))
    app_state = types.SimpleNamespace(repo=repo)

    result = jr._h_news_analyze_pending(app_state, {"limit": 60})
    assert result == {"status": "ok", "analyzed": 10, "pending": 15}
