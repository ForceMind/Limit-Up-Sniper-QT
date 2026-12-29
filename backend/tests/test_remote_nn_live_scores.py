"""Remote API tests for stored intraday model scores."""
from __future__ import annotations

import types
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services.bar_nn_server import save_live_score_snapshot

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(data_dir, mid="m_live1"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="实时打分测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    return ModelStore(str(data_dir)).save(m)


def _post(env, task, **params):
    return env.client.post("/api/remote/task", json={"task": task, **params},
                           headers={"X-API-Key": _KEY})


def test_model_id_rejected_with_400(env):

    r = _post(env, "nn_live_scores_times", network_id="m_nope")
    assert r.status_code == 400


def test_no_data_yet_defaults_to_today(env):
    """省略 date 时用**今天**(与每日打分缺省"最新一份"不同, 因为日内快照没有"最新
    有数据的那天"这个概念——一天没有就是没有, 不该悄悄回落到别的历史日期)。"""
    _make_model(env.dd, "m_live1")
    r = _post(env, "nn_live_scores_times", network_id="net_live1")
    assert r.status_code == 200
    body = r.json()
    assert body["times"] == []
    assert body["day"] == date.today().isoformat()

    r2 = _post(env, "nn_live_scores", network_id="net_live1")
    assert r2.status_code == 200
    assert r2.json()["status"] == "no_data"


def test_times_and_scores_pagination_and_search(env):
    _make_model(env.dd, "m_live1")
    frame = {f"{i:06d}.SZ": (0.001 * i, 10.0 + i, True) for i in range(250)}
    save_live_score_snapshot(str(env.dd), "2026-08-04", "0950", "net_live1", frame)
    save_live_score_snapshot(str(env.dd), "2026-08-04", "1005", "net_live1", frame)

    times = _post(env, "nn_live_scores_times", network_id="net_live1", date="2026-08-04").json()
    assert times["times"] == ["0950", "1005"]


    r = _post(env, "nn_live_scores", network_id="net_live1", date="2026-08-04")
    body = r.json()
    assert body["time"] == "1005"
    assert body["total"] == 250
    assert len(body["items"]) == 100
    assert body["items"][0]["rank"] == 1


    r2 = _post(env, "nn_live_scores", network_id="net_live1", date="2026-08-04", time="0950")
    assert r2.json()["time"] == "0950"


    r3 = _post(env, "nn_live_scores", network_id="net_live1", date="2026-08-04", limit=50, offset=200)
    items3 = r3.json()["items"]
    assert len(items3) == 50
    assert items3[0]["rank"] == 201


    r4 = _post(env, "nn_live_scores", network_id="net_live1", date="2026-08-04", q="000249")
    items4 = r4.json()["items"]
    assert len(items4) == 1 and items4[0]["symbol"] == "000249.SZ"


def test_live_scores_endpoint_is_read_only(env):
    """只读查询不该在数据目录里产生任何新文件。"""
    _make_model(env.dd, "m_live1")
    frame = {"000001.SZ": (0.5, 10.0, True)}
    save_live_score_snapshot(str(env.dd), "2026-08-04", "1000", "net_live1", frame)
    before = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    _post(env, "nn_live_scores", network_id="net_live1", date="2026-08-04")
    _post(env, "nn_live_scores_times", network_id="net_live1", date="2026-08-04")
    after = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    assert before == after


def test_remote_exposes_timeline_same_as_qtadmin(env):
    """新面板消费的两条 timeline 只挂 qtadmin 时, 运维通道(X-API-Key)验证不了它的
    数据契约 —— 每条 nn_* 查询都应 remote/qtadmin 双通道可达。"""
    _make_model(env.dd, "m_tl_r")
    for hhmm in ("0945", "1000"):
        save_live_score_snapshot(str(env.dd), "2026-08-04", hhmm, "net_tl_r",
                                 {f"SZ.{i:06d}": (0.01 * i, 10.0, i % 2 == 0) for i in range(40)})

    r = _post(env, "nn_live_scores_timeline", network_id="net_tl_r", date="2026-08-04", top_n=5)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["times"] == ["0945", "1000"]
    fr = body["frames"][0]
    assert len(fr["top"]) == 5 and fr["scorable"] == 40 and fr["tradable"] == 20
    assert "median" in fr and "p90" in fr
    assert "items" not in fr, "聚合接口不该回传全市场明细"


    r2 = _post(env, "nn_live_neurons_timeline", network_id="net_tl_r", date="2026-08-04")
    assert r2.status_code == 200 and r2.json()["status"] == "no_data"


def test_remote_timeline_model_id_rejected_with_400(env):
    r = _post(env, "nn_live_scores_timeline", network_id="m_nope")
    assert r.status_code == 400


def test_remote_nn_networks(env):

    import numpy as np

    from app.services.quant_models import Genome, ModelStore, QuantModel


    np.savez(env.dd / "bar_nn_weights.npz", w=np.zeros(1))
    for mid, cap in (("m_net_a", 30000.0), ("m_net_b", 300000.0)):
        m = QuantModel(id=mid, name=f"网络测试{mid}", source="nn",
                       genome=Genome(strategy_id="bar_nn_portfolio",
                                     params={"engine": "external_rebalance"},
                                     holding_days=1, max_positions=15),
                       initial_capital=cap, status="running")
        ModelStore(str(env.dd)).save(m)
    r = _post(env, "nn_networks")
    assert r.status_code == 200
    nets = r.json()["networks"]

    assert len(nets) == 1
    assert sorted(nets[0]["model_ids"]) == ["m_net_a", "m_net_b"]
