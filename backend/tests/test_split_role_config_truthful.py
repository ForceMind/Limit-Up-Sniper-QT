from __future__ import annotations

import asyncio
import io
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import ext_data as ext_data_api
from app.api import settings as settings_api
from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField
from app.services.ext_pull import PullScheduler


class _FakeRequest:
    """仿 FastAPI Request: 被测接口只取 request.app.state.* 两个东西。"""

    def __init__(self, data_dir, scheduler=None):
        store = type("S", (), {"data_dir": data_dir})()
        repo = type("R", (), {"store": store})()
        state = type("St", (), {"repo": repo})()
        if scheduler is not None:
            state.scheduler = scheduler
        self.app = type("A", (), {"state": state})()


def _pull_body(url: str = "http://fake.invalid/x", enabled: bool = False):
    return ext_data_api.PullConfigReq(url=url, enabled=enabled, schedule_minutes=30)


def test_configure_pull_without_scheduler_saves_and_admits_not_applied(
        tmp_path, monkeypatch):
    '纯 api 角色形态(PullScheduler 从未 start): 配置落盘 + 200 + applied=False'
    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(id="p1", label="表", mode="snapshot",
                           fields=[ExtField("symbol", "string")]))


    monkeypatch.setattr(ext_data_api, "pull_scheduler", PullScheduler())

    resp = ext_data_api.configure_pull(
        _FakeRequest(tmp_path), "p1", _pull_body(url="http://new.invalid/y"))

    assert resp["status"] == "ok"
    assert resp["applied"] is False, "本进程没有调度器, 不许声称已应用"
    assert resp["note"], "未应用时必须给出中文说明, 不许静默"
    assert "已保存" in resp["note"] and "调度器" in resp["note"]

    assert store.get("p1").pull.url == "http://new.invalid/y"


def test_configure_pull_with_running_scheduler_reports_applied(tmp_path):
    """worker/all 形态: 调度器在跑 → applied=True 且不带 note。"""
    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(id="p2", label="表", mode="snapshot",
                           fields=[ExtField("symbol", "string")]))
    sched = PullScheduler()

    async def _call():
        sched.start(tmp_path)
        try:
            resp = ext_data_api.configure_pull(
                _FakeRequest(tmp_path), "p2", _pull_body(enabled=False))
            await asyncio.sleep(0)
            return resp
        finally:
            sched.stop()

    import app.api.ext_data as mod
    old = mod.pull_scheduler
    mod.pull_scheduler = sched
    try:
        resp = asyncio.run(_call())
    finally:
        mod.pull_scheduler = old

    assert resp["applied"] is True
    assert resp["note"] is None


def test_configure_pull_reports_refresh_failure_instead_of_500(tmp_path, monkeypatch):
    """refresh 真的炸了(非"没调度器"): 配置已落盘, 仍返回 200 但如实带错误说明。"""
    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(id="p3", label="表", mode="snapshot",
                           fields=[ExtField("symbol", "string")]))

    class _Boom(PullScheduler):
        def refresh(self, data_dir):
            raise RuntimeError("模拟事件循环已关闭")

    monkeypatch.setattr(ext_data_api, "pull_scheduler", _Boom())

    resp = ext_data_api.configure_pull(_FakeRequest(tmp_path), "p3", _pull_body())
    assert resp["applied"] is False
    assert "模拟事件循环已关闭" in resp["note"], "失败原因必须透给调用方, 不许吞"


def test_pull_scheduler_refresh_returns_false_only_when_inactive(tmp_path):
    """refresh 的返回值本身是判据来源, 单独锁死它的真值表。"""
    idle = PullScheduler()
    assert idle.is_active() is False
    assert idle.refresh(tmp_path) is False

    async def _started():
        s = PullScheduler()
        s.start(tmp_path)
        try:
            assert s.is_active() is True
            return s.refresh(tmp_path)
        finally:
            s.stop()

    assert asyncio.run(_started()) is True

    async def _after_stop():
        s = PullScheduler()
        s.start(tmp_path)
        s.stop()
        return s.is_active(), s.refresh(tmp_path)

    assert asyncio.run(_after_stop()) == (False, False)


class _FakeScheduler:
    """只记录 reschedule_job 调用的假 APScheduler。"""

    def __init__(self):
        self.rescheduled: list[str] = []

    def reschedule_job(self, job_id, trigger=None):
        self.rescheduled.append(job_id)


@pytest.fixture
def _prefs_dir(tmp_path, monkeypatch):
    from app.config import settings as app_settings
    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    return tmp_path


def _client(scheduler=None) -> TestClient:
    """只挂 settings 路由的最小 app —— 走真实 HTTP 栈, 才能测到 response_model 校验
    (instruments-schedule 修复前的 500 正是死在这一层, 直接调函数看不出来)。"""
    app = FastAPI()
    app.include_router(settings_api.router)
    app.state.scheduler = scheduler
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("path", "job_id", "hour", "minute"),
    [
        ("/api/settings/preferences/pipeline-schedule", "daily_pipeline", 17, 5),
        ("/api/settings/preferences/instruments-schedule", "pre_market_instruments", 8, 40),
    ],
)
def test_schedule_without_scheduler_is_200_and_admits_not_applied(
        _prefs_dir, path, job_id, hour, minute):
    '无调度器(纯 api 角色): 200 + 时间已保存 + applied=False + 中文说明'
    r = _client(scheduler=None).put(path, json={"hour": hour, "minute": minute})

    assert r.status_code == 200, f"无调度器时不该失败, 实际 {r.status_code}: {r.text}"
    body = r.json()
    assert (body["hour"], body["minute"]) == (hour, minute)
    assert body["applied"] is False, "本进程没重排任何 job, 不许声称已生效"
    assert body["note"] and "未运行调度器" in body["note"]


    from app.services import preferences
    key = "pipeline_schedule" if job_id == "daily_pipeline" else "instruments_schedule"
    assert preferences.load()[key] == {"hour": hour, "minute": minute}


@pytest.mark.parametrize(
    ("path", "job_id"),
    [
        ("/api/settings/preferences/pipeline-schedule", "daily_pipeline"),
        ("/api/settings/preferences/instruments-schedule", "pre_market_instruments"),
    ],
)
def test_schedule_with_scheduler_reports_applied(_prefs_dir, path, job_id):
    """有调度器(worker/all): 真的重排了对应 job, applied=True 且无 note。"""
    sched = _FakeScheduler()
    r = _client(scheduler=sched).put(path, json={"hour": 16, "minute": 30})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] is True and body["note"] is None
    assert sched.rescheduled == [job_id], f"应重排 {job_id}, 实际 {sched.rescheduled}"


_BLOCK = 0.4


_MIN_HEARTBEATS = 20


def test_upload_data_runs_sync_work_off_the_event_loop(tmp_path, monkeypatch):
    '解析 / 写 Parquet / 刷视图三段都必须在别的线程里跑, 且事件循环保持响应'
    import polars as pl

    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(
        id="u1", label="上传表", mode="snapshot",
        fields=[ExtField("symbol", "string"), ExtField("v", "float")]))

    seen: dict[str, int] = {}

    def _slow_load(content, suffix, config, data_dir):
        seen["load"] = threading.get_ident()
        time.sleep(_BLOCK)
        return pl.DataFrame({"symbol": ["000001.SZ"], "v": [1.5]})

    def _slow_write(df, config, data_dir, snapshot_date=None):
        seen["write"] = threading.get_ident()
        time.sleep(_BLOCK)
        return len(df)

    def _slow_refresh(request):
        seen["refresh"] = threading.get_ident()
        time.sleep(_BLOCK)

    monkeypatch.setattr(ext_data_api, "_load_upload_dataframe", _slow_load)
    monkeypatch.setattr(ext_data_api, "write_ext_parquet", _slow_write)
    monkeypatch.setattr(ext_data_api, "_refresh_views", _slow_refresh)

    gaps: list[float] = []

    async def _scenario():
        loop_thread = threading.get_ident()


        await asyncio.to_thread(lambda: None)

        async def _heartbeat():
            last = time.perf_counter()
            while True:
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        hb = asyncio.create_task(_heartbeat())
        try:
            result = await ext_data_api.upload_data(
                _FakeRequest(tmp_path), "u1", _upload_file(b"symbol,v\n000001.SZ,1.5\n"))
        finally:
            hb.cancel()
        return result, loop_thread

    result, loop_thread = asyncio.run(_scenario())

    assert result["status"] == "ok" and result["rows"] == 1
    assert set(seen) == {"load", "write", "refresh"}, f"有段落没被调用: {seen}"
    for name, ident in seen.items():
        assert ident != loop_thread, f"{name} 在事件循环线程里同步跑, 必须 asyncio.to_thread"
    assert len(gaps) >= _MIN_HEARTBEATS, (
        f"事件循环被同步阻塞: 三段共 {3 * _BLOCK:.1f}s 里 10ms 心跳只跳了 "
        f"{len(gaps)} 次(应 ≥{_MIN_HEARTBEATS}), 最大间隔 "
        f"{max(gaps) * 1000:.0f}ms —— 同步段必须 asyncio.to_thread")


def test_upload_data_end_to_end_still_writes_rows(tmp_path, monkeypatch):
    """回归: 把解析段抽成 _load_upload_dataframe 后, 真实 CSV 上传链路仍然正确。"""
    import polars as pl

    store = ExtConfigStore(tmp_path)
    store.upsert(ExtConfig(
        id="u2", label="上传表", mode="snapshot",
        fields=[ExtField("symbol", "string"), ExtField("v", "float")],
        symbol_map={"type": "mapped", "col": "symbol"}))

    monkeypatch.setattr(ext_data_api, "_refresh_views", lambda request: None)

    csv = b"symbol,v\n000001.SZ,1.5\n600000.SH,2.5\n"
    result = asyncio.run(ext_data_api.upload_data(
        _FakeRequest(tmp_path), "u2", _upload_file(csv), snapshot_date="2026-09-01"))

    assert result == {"status": "ok", "rows": 2, "date": "2026-09-01"}
    out = tmp_path / "ext_data" / "u2" / "part.parquet"
    assert out.exists()
    df = pl.read_parquet(out)
    assert sorted(df["symbol"].to_list()) == ["000001.SZ", "600000.SH"]
    assert sorted(df["v"].to_list()) == [1.5, 2.5]


def _upload_file(content: bytes, filename: str = "x.csv"):
    from fastapi import UploadFile
    return UploadFile(file=io.BytesIO(content), filename=filename)
