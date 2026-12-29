from __future__ import annotations

import json
import types
from datetime import date

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.api.qtadmin import nn_live_neurons, nn_live_neurons_times
from app.services.bar_nn_live_neurons import _barnn_live_neurons_dir

_KEY = "test-remote-key"


def _write_snapshot(dd, model_id, day, hhmm):
    d = _barnn_live_neurons_dir(dd)
    (d / f"{model_id}_{day.replace('-', '')}_{hhmm}.json").write_text(
        json.dumps({"as_of": day, "time": hhmm, "stocks": [{"symbol": "000001", "score": 0.1}]}),
        encoding="utf-8")


def _make_model(data_dir, mid="m_neu1"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="实时神经元测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    return ModelStore(str(data_dir)).save(m)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _post(env, task, **params):
    return env.client.post("/api/remote/task", json={"task": task, **params},
                           headers={"X-API-Key": _KEY})


def test_remote_model_id_rejected_with_400(env):
    """传 model_id 进网络级接口 → 400(两个命名空间已分开, 见 qtadmin._require_network)。"""
    r = _post(env, "nn_live_neurons_times", network_id="m_nope")
    assert r.status_code == 400


def test_remote_defaults_to_today_and_reads_snapshot(env):
    _make_model(env.dd, "m_neu1")
    today = date.today().isoformat()
    _write_snapshot(env.dd, "net_neu1", today, "0950")

    times = _post(env, "nn_live_neurons_times", network_id="net_neu1").json()
    assert times["day"] == today
    assert times["times"] == ["0950"]

    r = _post(env, "nn_live_neurons", network_id="net_neu1").json()
    assert r["status"] == "ok"
    assert r["time"] == "0950"
    assert r["stocks"][0]["symbol"] == "000001"


def _fake_request(tmp_path):
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=str(tmp_path)))
    state = types.SimpleNamespace(repo=repo)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state))


def test_qtadmin_model_id_rejected_with_400(tmp_path):
    with pytest.raises(HTTPException) as e:
        nn_live_neurons_times(_fake_request(tmp_path), network_id="m_nope")
    assert e.value.status_code == 400


def test_qtadmin_defaults_to_today_and_reads_snapshot(tmp_path):
    _make_model(tmp_path, "m_neu2")
    today = date.today().isoformat()
    _write_snapshot(tmp_path, "net_neu2", today, "1005")

    times = nn_live_neurons_times(_fake_request(tmp_path), network_id="net_neu2", date="")
    assert times["day"] == today
    assert times["times"] == ["1005"]

    r = nn_live_neurons(_fake_request(tmp_path), network_id="net_neu2", date="", time="")
    assert r["status"] == "ok"
    assert r["time"] == "1005"
