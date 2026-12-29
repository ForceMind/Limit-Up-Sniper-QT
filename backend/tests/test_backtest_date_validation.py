from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import backtest as bt_api
from app.config import settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    """与 test_backtest_admission_gate.py 同款 client 夹具(不用 `with TestClient`,
    避免关闭进程级全局线程池)。"""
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


def test_sse_malformed_start_date_returns_clean_error_not_500(client):
    'start 传一个 `date.fromisoformat` 解析不了的字符串: 原来直接从协程正文抛'
    with client.stream("GET", "/api/backtest/strategy/stream",
                       params={"strategy_id": "probe", "start": "not-a-date"}) as res:
        assert res.status_code != 500, "非法日期字符串仍然产生了裸 500"
        assert res.status_code == 200, res.text
        assert "text/event-stream" in res.headers.get("content-type", "")
        lines = list(res.iter_lines())
    body = "".join(lines)
    assert "event: error" in body, f"没有走 SSE error 事件上报: {lines[:5]}"
    assert "日期格式非法" in body, f"错误文案没有说明是日期解析失败: {lines[:5]}"


def test_sse_malformed_end_date_returns_clean_error_not_500(client):
    """同上, 换成 end 传非法字符串(原代码里 end 的解析先于 start, 单独验证覆盖到)。"""
    with client.stream("GET", "/api/backtest/strategy/stream",
                       params={"strategy_id": "probe", "end": "2024-13-40"}) as res:
        assert res.status_code != 500, "非法日期字符串仍然产生了裸 500"
        assert res.status_code == 200, res.text
        lines = list(res.iter_lines())
    body = "".join(lines)
    assert "event: error" in body, f"没有走 SSE error 事件上报: {lines[:5]}"
    assert "日期格式非法" in body, f"错误文案没有说明是日期解析失败: {lines[:5]}"


def test_sse_malformed_date_does_not_create_a_zombie_job(client):
    """日期解析失败必须走"校验失败不建 job"的既有惯例(与 JSON 非法/范围超限同一惯例),
    否则会在 `_running_jobs` 里留一个永远 done=False 的僵尸, 靠 5 分钟 TTL 才清得掉。
    """
    from app.api.backtest import _running_jobs
    key_before = set(_running_jobs.keys())
    with client.stream("GET", "/api/backtest/strategy/stream",
                       params={"strategy_id": "probe_zombie_check", "start": "garbage"}) as res:
        list(res.iter_lines())
    assert set(_running_jobs.keys()) == key_before, "非法日期仍然建了 job(僵尸风险)"


@pytest.mark.parametrize("guard_flag", [False, True])
def test_guard_rejects_inverted_range_regardless_of_flag(monkeypatch, guard_flag):
    '`_guard_server_backtest_range`(factor_run/strategy_run 共用)以前只查"区间超长",'
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    end = date(2025, 1, 1)
    start = date(2026, 1, 1)
    with pytest.raises(HTTPException) as ei:
        bt_api._guard_server_backtest_range(start, end)
    assert ei.value.status_code == 400
    assert "日期区间非法" in str(ei.value.detail)


@pytest.mark.parametrize("guard_flag", [False, True])
def test_validate_backtest_range_rejects_inverted_range_regardless_of_flag(monkeypatch, guard_flag):
    """同上, 直接测底层纯函数(SSE 路由用的是这个, 不是会 raise 的
    `_guard_server_backtest_range`——见其 docstring: 需要在两种上报方式间共享同一判据)。
    """
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    error = bt_api._validate_backtest_range(date(2026, 1, 1), date(2025, 1, 1))
    assert error is not None
    assert "日期区间非法" in error


@pytest.mark.parametrize("guard_flag", [False, True])
def test_equal_start_end_is_not_treated_as_inverted(monkeypatch, guard_flag):
    """start == end(单日回测)是合法请求, 不该被新增的"起止颠倒"检查误伤——只有
    start 严格晚于 end 才是非法。"""
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    same_day = date(2025, 6, 1)
    assert bt_api._validate_backtest_range(same_day, same_day) is None
    bt_api._guard_server_backtest_range(same_day, same_day)


@pytest.mark.parametrize("guard_flag", [False, True])
def test_validate_backtest_range_accepts_normal_short_range(monkeypatch, guard_flag):
    """一个几天长、起止顺序正确的常规区间, 无论开关状态如何都不该被拒。"""
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    end = date(2026, 6, 1)
    start = end - timedelta(days=10)
    assert bt_api._validate_backtest_range(start, end) is None
    bt_api._guard_server_backtest_range(start, end)


def test_validate_backtest_range_still_gates_overlong_range_when_flag_on(monkeypatch):
    """确认重构没有削弱既有的"区间过长"检查: 开关打开时, 顺序正确但超过
    BACKTEST_MAX_SERVER_DAYS 的区间依旧要被拒(这是本次改动之前就有的行为)。"""
    monkeypatch.setattr(settings, "backtest_range_guard", True)
    end = date(2026, 6, 1)
    start = end - timedelta(days=bt_api.BACKTEST_MAX_SERVER_DAYS + 30)
    error = bt_api._validate_backtest_range(start, end)
    assert error == bt_api.BACKTEST_SERVER_GUARD_MESSAGE


def test_validate_backtest_range_allows_overlong_range_when_flag_off():
    """确认重构没有意外收紧默认行为: 开关关闭(默认值)时, 超长但顺序正确的区间
    仍然放行——这条检查本来就是 opt-in 的资源保护策略, 不是本次要修的问题。"""
    assert settings.backtest_range_guard is False, "此测试假定默认值未被前面的用例污染"
    end = date(2026, 6, 1)
    start = end - timedelta(days=bt_api.BACKTEST_MAX_SERVER_DAYS + 30)
    assert bt_api._validate_backtest_range(start, end) is None


@pytest.mark.parametrize("guard_flag", [False, True])
def test_factor_run_rejects_inverted_range_400_via_http(client, monkeypatch, guard_flag):
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    res = client.post("/api/backtest/factor/run", json={
        "factor_name": "probe_factor",
        "start": "2026-01-01", "end": "2025-01-01",
    })
    assert res.status_code == 400, res.text
    assert "日期区间非法" in res.text


@pytest.mark.parametrize("guard_flag", [False, True])
def test_strategy_run_rejects_inverted_range_400_via_http(client, monkeypatch, guard_flag):
    monkeypatch.setattr(settings, "backtest_range_guard", guard_flag)
    res = client.post("/api/backtest/strategy/run", json={
        "strategy_id": "probe_strategy",
        "start": "2026-01-01", "end": "2025-01-01",
    })
    assert res.status_code == 400, res.text
    assert "日期区间非法" in res.text
