from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-remote-key"


class _FakeEngine:
    def __init__(self, names):
        self._names = names

    def list_strategies(self):
        return [{"id": f"s{i}", "name": n, "public_example": n.startswith("示例")} for i, n in enumerate(self._names)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    from app.datacore.repository import DataStore, KlineRepository
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = KlineRepository(DataStore(tmp_path))
    app.state.strategy_engine = _FakeEngine(["示例均线", "示例趋势"])
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path, app=app)


def _post(env, task="smoke_test"):
    return env.client.post("/api/remote/task", json={"task": task},
                           headers={"X-API-Key": _KEY})


def test_smoke_test_requires_api_key(env):
    res = env.client.post("/api/remote/task", json={"task": "smoke_test"})
    assert res.status_code in (401, 403), "没有 X-API-Key 也能跑 smoke_test —— 鉴权被绕过了"


def test_smoke_test_does_not_need_admin_password_at_all(env):
    """核心诉求: 全程不涉及 /api/auth/login、不需要任何 cookie。"""
    res = _post(env)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok", f"应该全部通过: {body}"
    assert "strategies" in body["checks"] and "paper_smoke" in body["checks"]


def test_smoke_test_fails_when_factor_strategy_missing(env):
    """策略引擎里没有"缩量连板"时必须报 fail 并点名, 不能悄悄放过。"""
    env.app.state.strategy_engine = _FakeEngine(["某个不相关的策略"])
    body = _post(env).json()
    assert body["status"] == "fail"
    assert "strategies" in body["fails"]
    assert body["checks"]["strategies"]["has_factor_strategy"] is False


def test_smoke_test_paper_smoke_verifies_t1(env):
    """paper_smoke 检查项本身要验证 T+1(当日买入禁当日卖出), 不是随便返回 true。"""
    body = _post(env).json()
    detail = body["checks"]["paper_smoke"]
    assert detail["buy"] is True
    assert detail["t1_reject_same_day"] is True


def test_smoke_test_never_touches_the_default_account(env):

    default_path = env.dd / "paper" / "account.json"
    before = default_path.read_bytes() if default_path.exists() else None
    _post(env)
    after = default_path.read_bytes() if default_path.exists() else None
    assert before == after, "smoke_test 碰到了默认账户文件"

    leftovers = list((env.dd / "paper").glob("smoke_*.json")) if (env.dd / "paper").exists() else []
    assert not leftovers, f"一次性 smoke 账户没有清理干净: {leftovers}"


def test_smoke_test_instruments_check_is_soft(env):

    body = _post(env).json()
    assert "instruments" not in body["fails"], "空标的库被当成硬故障, 应该是软检查"
    assert body["checks"]["instruments"]["non_empty"] is False


def test_smoke_test_survives_a_broken_check_without_crashing(env, monkeypatch):
    """某一项检查内部抛异常时, 整个 task 不能连带 500 —— 应该把那一项标 fail
    并继续跑完其它检查, 让运维一次看到全貌而不是"报错就啥都不知道"。"""
    from app.services import paper_account

    def boom(*a, **k):
        raise RuntimeError("模拟磁盘故障")

    monkeypatch.setattr(paper_account.PaperAccount, "snapshot", boom)
    res = _post(env)
    assert res.status_code == 200, "单项检查异常不该让整个任务 500"
    body = res.json()
    assert body["status"] == "fail"
    assert "paper_account" in body["fails"]
    assert "strategies" not in body["fails"], "一项检查坏了不该连带拖垮其它检查"
