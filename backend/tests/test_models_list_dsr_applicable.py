"""模型列表的 dsr_applicable: 盘中/外部调仓模型不走日线回测, DSR 永远算不出, 界面不能再写「状态未知/重新回测即可」。"""
from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.services.quant_models import Genome, ModelStore, QuantModel


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    store = ModelStore(str(tmp_path))
    for mid, sid in (("m_intra00001", "intraday_news"), ("m_nnpf000001", "bar_nn_portfolio"),
                     ("m_daily00001", "example_ma_golden_cross")):
        store.save(QuantModel(id=mid, name=mid, source="test",
                              genome=Genome(strategy_id=sid, params={}, max_positions=5),
                              status="candidate", listed=False, initial_capital=30000.0))
    return TestClient(app)


def test_list_marks_which_models_can_have_dsr(client):
    by_id = {m["id"]: m for m in client.get("/api/models").json()["models"]}
    assert by_id["m_intra00001"]["dsr_applicable"] is False
    assert by_id["m_nnpf000001"]["dsr_applicable"] is False
    assert by_id["m_daily00001"]["dsr_applicable"] is True
