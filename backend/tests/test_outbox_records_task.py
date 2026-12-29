from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services.model_runner import record_action
from app.services.quant_models import Genome, ModelStore, QuantModel

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _task(env, task, **params):
    return env.client.post("/api/remote/task", json={"task": task, **params},
                           headers={"X-API-Key": _KEY})


def _register_model(dd, mid) -> QuantModel:
    m = QuantModel(id=mid, name=f"测试{mid}", source="test",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"}))
    return ModelStore(str(dd)).save(m)


def test_returns_raw_records_for_registered_model(env):
    _register_model(env.dd, "m_ob1")
    record_action(env.dd, "m_ob1", {"date": "2026-08-20", "side": "BUY",
                                    "code": "600000", "price": 10.0, "qty": 1000,
                                    "action_id": "a1", "reason": "测试原因"})
    record_action(env.dd, "m_ob1", {"date": "2026-08-21", "side": "SELL",
                                    "code": "600000", "price": 11.0, "qty": 1000,
                                    "action_id": "a2"})
    r = _task(env, "outbox_records", model_id="m_ob1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2
    ids = {rec["action_id"] for rec in body["records"]}
    assert ids == {"a1", "a2"}
    a1 = next(rec for rec in body["records"] if rec["action_id"] == "a1")
    assert a1["reason"] == "测试原因" and a1["code"] == "600000"


def test_filters_by_action_ids(env):
    _register_model(env.dd, "m_ob2")
    for i in range(5):
        record_action(env.dd, "m_ob2", {"date": "2026-08-20", "side": "BUY",
                                        "code": "600000", "price": 10.0, "qty": 100,
                                        "action_id": f"a{i}"})
    r = _task(env, "outbox_records", model_id="m_ob2", action_ids="a1,a3")
    body = r.json()
    assert body["total"] == 2
    assert {rec["action_id"] for rec in body["records"]} == {"a1", "a3"}


def test_malformed_action_ids_is_400_not_500(env):
    'action_ids 传成非list/非str的畸形值(如数字/布尔)必须报清楚的400,'
    _register_model(env.dd, "m_ob4")
    record_action(env.dd, "m_ob4", {"date": "2026-08-20", "side": "BUY",
                                    "code": "600000", "price": 10.0, "qty": 100,
                                    "action_id": "a1"})
    for bad in (123, True, 4.5):
        r = _task(env, "outbox_records", model_id="m_ob4", action_ids=bad)
        assert r.status_code == 400, f"action_ids={bad!r} 应报400, 实际{r.status_code}"


def test_unregistered_model_id_is_404_not_path_traversal(env):
    """model_id 必须是已注册模型——防止拿任意字符串(含路径穿越payload)当
    model_id 拼 model_actions/{id}.jsonl 路径。"""
    r = _task(env, "outbox_records", model_id="../../etc/passwd")
    assert r.status_code == 404


def test_no_model_id_is_404(env):


    r = _task(env, "outbox_records")
    assert r.status_code == 404


def test_no_outbox_file_is_empty_not_error(env):
    _register_model(env.dd, "m_ob3")
    r = _task(env, "outbox_records", model_id="m_ob3")
    body = r.json()
    assert body == {"task": "outbox_records", "model_id": "m_ob3",
                    "total": 0, "records": []}
