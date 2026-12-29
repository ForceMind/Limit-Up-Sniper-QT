from __future__ import annotations

import types

import pytest
from fastapi import HTTPException

from app.api.qtadmin import nn_daily_scores, nn_daily_scores_dates
from app.services.bar_nn_server import save_daily_scores
from app.services.quant_models import Genome, ModelStore, QuantModel


def _fake_request(tmp_path):
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=str(tmp_path)))
    state = types.SimpleNamespace(repo=repo)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state))


def _make_model(tmp_path, mid="m_scores1"):
    m = QuantModel(id=mid, name="打分测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    ModelStore(str(tmp_path)).save(m)


def test_unknown_model_raises_404(tmp_path):
    with pytest.raises(HTTPException) as e:
        nn_daily_scores_dates(_fake_request(tmp_path), model_id="m_nope")
    assert e.value.status_code == 404


def test_dates_and_pagination(tmp_path):
    _make_model(tmp_path)
    frame = {f"{i:06d}.SZ": (0.001 * i, 10.0, True) for i in range(120)}
    save_daily_scores(str(tmp_path), "2026-08-01", "m_scores1", frame, frame)
    save_daily_scores(str(tmp_path), "2026-08-03", "m_scores1", frame, frame)

    dates = nn_daily_scores_dates(_fake_request(tmp_path), model_id="m_scores1")
    assert dates["dates"] == ["2026-08-01", "2026-08-03"]

    r = nn_daily_scores(_fake_request(tmp_path), model_id="m_scores1", date="", q="",
                        limit=100, offset=0)
    assert r["day"] == "2026-08-03"
    assert r["total"] == 120
    assert len(r["items"]) == 100

    r2 = nn_daily_scores(_fake_request(tmp_path), model_id="m_scores1", date="",
                         q="", limit=100, offset=100)
    assert len(r2["items"]) == 20

    r3 = nn_daily_scores(_fake_request(tmp_path), model_id="m_scores1", date="2026-08-01",
                         q="000050", limit=100, offset=0)
    assert r3["day"] == "2026-08-01"
    assert len(r3["items"]) == 1 and r3["items"][0]["symbol"] == "000050.SZ"


def test_no_data_status(tmp_path):
    _make_model(tmp_path)
    r = nn_daily_scores(_fake_request(tmp_path), model_id="m_scores1", date="",
                        q="", limit=100, offset=0)
    assert r["status"] == "no_data"
