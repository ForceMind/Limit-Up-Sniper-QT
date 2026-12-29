from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(data_dir, mid="m_ext1"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="外部调仓测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    return ModelStore(str(data_dir)).save(m)


def _post(env, **body):
    return env.client.post("/api/remote/task",
                           json={"task": "submit_target_portfolio", **body},
                           headers={"X-API-Key": _KEY})


@pytest.mark.parametrize("bad_as_of", ["0000", "not-a-date", "9999-99-99", "2026-13-40"])
def test_illegal_as_of_rejected_with_400(env, bad_as_of):
    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=[{"code": "600000"}], as_of=bad_as_of)
    assert r.status_code == 400
    assert "as_of" in r.json()["detail"]


def test_missing_as_of_defaults_to_today_not_rejected(env, monkeypatch):
    """省略 as_of 应该走既有的"默认今天"行为, 不该被这次改动误伤到 400。"""
    _make_model(env.dd, "m_ext1")


    r = _post(env, model_id="m_ext1", targets=[])
    assert r.status_code == 200, r.text
    assert r.json()["as_of"]


def test_string_list_targets_rejected_with_400_not_500(env):

    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=["600000", "600001"])
    assert r.status_code == 400, r.text
    assert "targets" in r.json()["detail"]


@pytest.mark.parametrize("bad_targets", [
    ["600000"],
    [{"code": "600000"}, "600001"],
    [None, {"code": "600000"}],
    [123],
])
def test_various_malformed_target_elements_rejected_with_400(env, bad_targets):
    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=bad_targets)
    assert r.status_code == 400, r.text


def test_valid_dict_targets_still_accepted(env):
    """回归: 校验只挡非法形态, 正常的 [{"code": ...}] 不受影响, 走到200。"""
    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=[{"code": "600000"}])
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("bad_targets", [
    [{}],
    [{"code": ""}],
    [{"code": "  "}],
    [{"code": "600000"}, {}],
    [{"other_field": "600000"}],
])
def test_targets_with_missing_code_rejected_with_400_not_liquidated(env, bad_targets):
    """畸形元素必须被拒(400), 不能悄悄归一成空 codes 再被执行层当成"清仓"。"""
    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=bad_targets)
    assert r.status_code == 400, r.text
    assert "code" in r.json()["detail"]


def test_explicit_empty_list_still_allowed(env):
    """区分开: **显式**提交 targets=[] (调用方明确表达"清空目标") 仍然放行,
    不是这次修的对象——只挡"元素非法导致归一为空"这一种情形。"""
    _make_model(env.dd, "m_ext1")
    r = _post(env, model_id="m_ext1", targets=[])
    assert r.status_code == 200, r.text
