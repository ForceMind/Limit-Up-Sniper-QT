from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services.bar_nn_server import save_daily_scores

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(data_dir, mid="m_scores1"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="打分测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    return ModelStore(str(data_dir)).save(m)


def _post(env, task, **params):
    return env.client.post("/api/remote/task", json={"task": task, **params},
                           headers={"X-API-Key": _KEY})


def test_unknown_model_404(env):
    r = _post(env, "nn_daily_scores_dates", model_id="m_nope")
    assert r.status_code == 404


def test_no_data_yet(env):
    _make_model(env.dd, "m_scores1")
    r = _post(env, "nn_daily_scores_dates", model_id="m_scores1")
    assert r.status_code == 200
    assert r.json()["dates"] == []

    r2 = _post(env, "nn_daily_scores", model_id="m_scores1")
    assert r2.status_code == 200
    assert r2.json()["status"] == "no_data"


def test_dates_and_scores_pagination_and_search(env):
    _make_model(env.dd, "m_scores1")
    frame = {f"{i:06d}.SZ": (0.001 * i, 10.0 + i, True) for i in range(250)}
    save_daily_scores(str(env.dd), "2026-08-01", "m_scores1", frame, frame)
    save_daily_scores(str(env.dd), "2026-08-03", "m_scores1", frame, frame)

    dates = _post(env, "nn_daily_scores_dates", model_id="m_scores1").json()
    assert dates["dates"] == ["2026-08-01", "2026-08-03"]


    r = _post(env, "nn_daily_scores", model_id="m_scores1")
    body = r.json()
    assert body["day"] == "2026-08-03"
    assert body["total"] == 250
    assert len(body["items"]) == 100
    assert body["items"][0]["rank"] == 1


    r2 = _post(env, "nn_daily_scores", model_id="m_scores1", date="2026-08-01")
    assert r2.json()["day"] == "2026-08-01"


    r3 = _post(env, "nn_daily_scores", model_id="m_scores1", limit=50, offset=200)
    items3 = r3.json()["items"]
    assert len(items3) == 50
    assert items3[0]["rank"] == 201


    r4 = _post(env, "nn_daily_scores", model_id="m_scores1", q="000249")
    items4 = r4.json()["items"]
    assert len(items4) == 1 and items4[0]["symbol"] == "000249.SZ"


def test_scores_endpoint_is_read_only(env):
    """只读查询不该在数据目录里产生任何新文件。"""
    _make_model(env.dd, "m_scores1")
    frame = {"000001.SZ": (0.5, 10.0, True)}
    save_daily_scores(str(env.dd), "2026-08-03", "m_scores1", frame, frame)
    before = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    _post(env, "nn_daily_scores", model_id="m_scores1")
    _post(env, "nn_daily_scores_dates", model_id="m_scores1")
    after = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    assert before == after
