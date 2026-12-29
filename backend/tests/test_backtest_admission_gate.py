from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import backtest as bt_api


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app
    app.state.repo = KlineRepository(DataStore(tmp_path))
    app.state.strategy_engine = object()

    from app.services import auth as auth_service
    auth_service.set_password("admin-pw-123456")
    tok = auth_service.verify_and_create_session("admin-pw-123456", username="admin")

    c = TestClient(app)
    c.cookies.set("tf_session", tok)
    yield c


@pytest.fixture
def _drain_slots():
    """手动占满全部并发名额, 模拟"当前已经在跑 N 个回测"; 用完必须归还。"""
    n = bt_api.BACKTEST_MAX_CONCURRENT
    held = [bt_api._backtest_slots.acquire(blocking=False) for _ in range(n)]
    assert all(held), "测试前提: 名额本应是满的(空闲), 拿不满说明别的测试漏还了"
    yield n
    for _ in range(n):
        bt_api._backtest_slots.release()


def test_admission_context_manager_rejects_when_exhausted(_drain_slots):
    with pytest.raises(Exception) as ei:
        with bt_api._admit_backtest_sync():
            pytest.fail("不该拿到名额")
    assert ei.value.status_code == 503
    assert "上限" in str(ei.value.detail)


def test_admission_context_manager_releases_on_success():
    """拿到名额执行完必须归还, 不能越用越少(否则跑几次就永久锁死)。"""
    before = bt_api._backtest_slots._value
    with bt_api._admit_backtest_sync():
        assert bt_api._backtest_slots._value == before - 1
    assert bt_api._backtest_slots._value == before


def test_admission_context_manager_releases_on_exception():
    """svc.run 内部抛异常也必须归还名额, 否则一次失败的回测永久占位。"""
    before = bt_api._backtest_slots._value
    with pytest.raises(ValueError):
        with bt_api._admit_backtest_sync():
            raise ValueError("模拟计算失败")
    assert bt_api._backtest_slots._value == before


def test_all_three_sync_entrypoints_call_the_gate():
    import inspect
    for fn in (bt_api.run, bt_api.factor_run, bt_api.strategy_run):
        src = inspect.getsource(fn)
        assert "_admit_backtest_sync" in src, (
            f"{fn.__name__} 没有接入并发准入闸 —— 又变成不限并发的直接跑了")


def test_sync_endpoint_returns_503_when_busy(client, _drain_slots):
    """真走一次 HTTP 请求(不是只调函数), 证明闸真的长在请求路径上。"""
    res = client.post("/api/backtest/run", json={
        "symbols": ["600000"], "entries": ["x"], "exits": ["y"],
    })
    assert res.status_code == 503
    assert "上限" in res.json()["detail"]


def test_sync_endpoint_succeeds_when_slots_free(client, monkeypatch):
    """闸不许误伤正常请求: 名额充足时该走的计算照常走(用桩替掉真实回测计算)。"""
    from dataclasses import dataclass

    @dataclass
    class _FakeResult:
        error: str = ""

    class _FakeService:
        def __init__(self, repo):
            pass

        def run(self, cfg):
            return _FakeResult()

    monkeypatch.setattr(bt_api, "BacktestService", _FakeService)
    res = client.post("/api/backtest/run", json={
        "symbols": ["600000"], "entries": ["x"], "exits": ["y"],
    })
    assert res.status_code == 200, res.text

    assert bt_api._backtest_slots._value == bt_api.BACKTEST_MAX_CONCURRENT


def test_sse_new_job_rejected_when_slots_exhausted_and_creates_no_job(client, _drain_slots):
    from app.api.backtest import _running_jobs
    key_before = set(_running_jobs.keys())

    with client.stream("GET", "/api/backtest/strategy/stream",
                       params={"strategy_id": "nonexistent_probe_strategy"}) as res:
        lines = list(res.iter_lines())
    body = "".join(lines)
    assert "error" in body and "上限" in body, f"没有收到并发上限的 error 事件: {lines[:5]}"


    assert set(_running_jobs.keys()) == key_before, "名额耗尽时仍然创建了 job(僵尸风险)"


def test_sse_reconnect_to_existing_job_does_not_consume_a_slot():
    '已经在跑的任务被第二个标签页/刷新重新订阅, 不该要求"还有空名额" ——'
    import inspect
    src = inspect.getsource(bt_api.strategy_stream)
    idx_job_none = src.index("if job is None:")
    idx_acquire = src.index("_backtest_slots.acquire")
    idx_reuse_return = src.index("job = _running_jobs.get(job_key)")
    assert idx_reuse_return < idx_job_none < idx_acquire, (
        "acquire 不在 'job is None' 分支内 —— 复用已有任务的连接会被误判为需要新名额")


def test_factor_run_uses_factor_default_days():
    import inspect
    src = inspect.getsource(bt_api.factor_run)
    assert "_resolve_start(req, end, FACTOR_DEFAULT_DAYS)" in src, (
        "factor_run 没有用 FACTOR_DEFAULT_DAYS 做默认回看区间")
    assert "_resolve_start(req, end, STRATEGY_DEFAULT_DAYS)" not in src


def test_strategy_run_uses_strategy_default_days():
    import inspect
    src = inspect.getsource(bt_api.strategy_run)
    assert "_resolve_start(req, end, STRATEGY_DEFAULT_DAYS)" in src, (
        "strategy_run 没有用 STRATEGY_DEFAULT_DAYS 做默认回看区间")
    assert "_resolve_start(req, end, FACTOR_DEFAULT_DAYS)" not in src


def test_strategy_stream_fallback_uses_strategy_default_days():
    """SSE 版策略回测: 空 start 且本地查不到最早日期时的回退窗口。"""
    import inspect
    src = inspect.getsource(bt_api.strategy_stream)
    idx = src.index("earliest or (end_date - timedelta(days=")
    line = src[idx:src.index("\n", idx)]
    assert "STRATEGY_DEFAULT_DAYS" in line, f"回退窗口用错了常量: {line}"


def test_default_days_constants_are_distinct_values():
    """两个常量本身的值/含义没有问题(180天 vs 3年), 错的是调用点选错了哪个 ——
    这条锁住"常量定义本身别被顺手改成一样的", 免得以后有人用改常量值的方式掩盖
    调用点没改对的事实。"""
    assert bt_api.FACTOR_DEFAULT_DAYS == 180
    assert bt_api.STRATEGY_DEFAULT_DAYS == 365 * 3


def test_oversized_request_rejected_413(client):
    """symbols × 自然日超上限 → 413 且错误信息给出可执行的缩范围建议。

    此前并发闸只挡"同时来太多个", 单个 5000 股×3 年的请求仍能独自打穿 2.2GB 容器。
    """
    from app.api.backtest import BACKTEST_MAX_CELLS
    res = client.post("/api/backtest/run", json={
        "symbols": [f"{600000+i:06d}" for i in range(5000)],
        "start": "2023-01-01", "end": "2026-01-01",
        "entries": ["close > open"], "exits": ["close < open"],
    })
    assert res.status_code == 413, res.text
    assert "回测规模超限" in res.text and f"{BACKTEST_MAX_CELLS:,}" in res.text


def test_normal_sized_request_passes_the_cap(client, monkeypatch):
    """常规规模(100 只×3 年 ≈ 44 万格)不被误伤 —— 应穿过规模闸到达服务层。"""
    from app.services.backtest import BacktestService

    def _boom(self, cfg):
        raise RuntimeError("到达服务层")

    monkeypatch.setattr(BacktestService, "run", _boom)


    with pytest.raises(RuntimeError, match="到达服务层"):
        client.post("/api/backtest/run", json={
            "symbols": [f"{600000+i:06d}" for i in range(100)],
            "start": "2023-01-01", "end": "2026-01-01",
            "entries": ["close > open"], "exits": ["close < open"],
        })


def test_inverted_date_range_rejected_400(client):
    res = client.post("/api/backtest/run", json={
        "symbols": ["600000"], "start": "2026-01-01", "end": "2025-01-01",
        "entries": ["close > open"], "exits": ["close < open"],
    })
    assert res.status_code == 400
