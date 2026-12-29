from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.api import remote as remote_api
from app.services.model_runner import auto_promote_running, record_action
from app.services.quant_models import Genome, ModelStore, QuantModel

_KEY = "test-remote-key"


def _model(mid, *, status="running", listed=False, trial_started_at=""):
    return QuantModel(
        id=mid, name=f"测试{mid}", source="test",
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance"},
                      holding_days=5, max_positions=30),
        initial_capital=300_000.0, status=status, listed=listed,
        trial_started_at=trial_started_at,
    )


def test_legacy_model_without_trial_started_at_counts_all_history(tmp_path):
    """没经过新入口盖章的存量模型: 维持老行为(数全部历史交割日), 不因迁移误伤
    当前正在观察中的模型。"""
    store = ModelStore(str(tmp_path))
    m = store.save(_model("m_legacy"))
    for d in ("2026-08-01", "2026-08-02", "2026-08-03"):
        record_action(tmp_path, m.id, {"date": d, "side": "hold"})
    assert auto_promote_running(store, tmp_path) == ["m_legacy"]


def test_restarted_trial_does_not_count_stale_dates_before_reset(tmp_path):
    """核心复现场景: 归档后重新拨回running(trial_started_at=今天)的模型,
    不该被上一轮试运行留下的旧交割记录冲线秒转正。"""
    store = ModelStore(str(tmp_path))
    m = store.save(_model("m_restart", trial_started_at="2026-08-26"))

    for d in ("2026-08-10", "2026-08-11", "2026-08-12"):
        record_action(tmp_path, m.id, {"date": d, "side": "hold"})
    assert auto_promote_running(store, tmp_path) == [], \
        "trial_started_at 之前的旧交割日不该被计入这轮观察窗口"


def test_restarted_trial_promotes_once_fresh_dates_reach_threshold(tmp_path):
    """同一个重启模型, 一旦 trial_started_at 之后真的攒够3个新交割日, 应正常转正
    (不是永久拦死, 只是不认旧记录)。"""
    store = ModelStore(str(tmp_path))
    m = store.save(_model("m_restart2", trial_started_at="2026-08-26"))
    for d in ("2026-08-10", "2026-08-11"):
        record_action(tmp_path, m.id, {"date": d, "side": "hold"})
    for d in ("2026-08-26", "2026-08-27", "2026-08-28"):
        record_action(tmp_path, m.id, {"date": d, "side": "hold"})
    assert auto_promote_running(store, tmp_path) == ["m_restart2"]


def test_boundary_date_equal_to_trial_started_at_counts(tmp_path):
    """trial_started_at 当天的交割记录算数(>=, 不是严格晚于) —— 当天开始试运行,
    当天就有交割属于正常情形。"""
    store = ModelStore(str(tmp_path))
    m = store.save(_model("m_boundary", trial_started_at="2026-08-26"))
    for d in ("2026-08-26", "2026-08-27", "2026-08-28"):
        record_action(tmp_path, m.id, {"date": d, "side": "hold"})
    assert auto_promote_running(store, tmp_path) == ["m_boundary"]


@pytest.fixture
def api_env(tmp_path):
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def test_status_endpoint_stamps_trial_started_at_on_real_transition(api_env):
    """candidate → running(真转入): 必须盖章今天日期。"""
    store = ModelStore(str(api_env.dd))
    m = store.save(_model("m_s1", status="candidate"))
    r = api_env.client.post(f"/api/models/{m.id}/status", json={"status": "running"})
    assert r.status_code == 200, r.text
    assert r.json()["trial_started_at"], "真正转入running必须盖章试运行起点"


def test_status_endpoint_idempotent_running_does_not_reset_stamp(api_env):
    """running → running(幂等重复调用): 不该重置已经盖好的试运行起点, 否则等于
    "谁都能靠反复点按钮无限延后观察窗口的起点"。"""
    store = ModelStore(str(api_env.dd))
    m = store.save(_model("m_s2", status="running", trial_started_at="2026-08-01"))
    r = api_env.client.post(f"/api/models/{m.id}/status", json={"status": "running"})
    assert r.status_code == 200, r.text
    assert r.json()["trial_started_at"] == "2026-08-01", \
        "同状态重复调用不该重置试运行起点"


def test_list_endpoint_unlist_while_active_stamps_trial_started_at(api_env):

    store = ModelStore(str(api_env.dd))
    m = store.save(_model("m_s3", status="active", listed=True))
    r = api_env.client.post(f"/api/models/{m.id}/list", json={"listed": False})
    assert r.status_code == 200, r.text
    reloaded = ModelStore(str(api_env.dd)).get(m.id)
    assert reloaded.status == "running"
    assert reloaded.trial_started_at, "active→running(下架)必须盖章试运行起点"


@pytest.fixture
def remote_env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _task(env, task, **params):
    r = env.client.post("/api/remote/task", json={"task": task, **params},
                        headers={"X-API-Key": _KEY})
    assert r.status_code == 200, r.text
    return r.json()


def test_remote_set_listed_unlist_while_active_stamps(remote_env):
    store = ModelStore(str(remote_env.dd))
    m = store.save(_model("m_r1", status="active", listed=True))
    _task(remote_env, "set_listed", model_id=m.id, listed=False)
    reloaded = ModelStore(str(remote_env.dd)).get(m.id)
    assert reloaded.status == "running"
    assert reloaded.trial_started_at

def test_restart_trial_resets_listed_status_and_stamp(remote_env):
    'restart_trial: 归档模型重新拉回全新一轮试运行, 一步到位——这正是今天'
    store = ModelStore(str(remote_env.dd))
    m = store.save(_model("m_r2", status="archived", listed=False,
                          trial_started_at="2026-08-10"))

    for d in ("2026-08-05", "2026-08-06", "2026-08-07"):
        record_action(remote_env.dd, m.id, {"date": d, "side": "hold"})
    out = _task(remote_env, "restart_trial", model_id=m.id)
    assert out["status"] == "running" and out["listed"] is False
    assert out["trial_started_at"] != "2026-08-10", "必须刷新成新的起点, 不是老值"

    reloaded = ModelStore(str(remote_env.dd)).get(m.id)
    assert reloaded.trial_started_at == out["trial_started_at"]

    assert auto_promote_running(ModelStore(str(remote_env.dd)), remote_env.dd) == []


def test_restart_trial_unknown_model_404(remote_env):
    r = remote_env.client.post("/api/remote/task",
                               json={"task": "restart_trial", "model_id": "m_nope"},
                               headers={"X-API-Key": _KEY})
    assert r.status_code == 404
