"""批量删除已归档模型: 只删「已归档且未上架」的, 其余跳过并给出原因; 页面上看到的和实际删的不偏差。"""
from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models_purge
from app.services.quant_models import Genome, ModelStore, QuantModel


@pytest.fixture
def env(tmp_path):
    app = FastAPI()
    app.include_router(models_purge.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), store=ModelStore(str(tmp_path)))


def _save(store, mid, *, status, listed=False):
    store.save(QuantModel(id=mid, name=f"模型{mid}", source="test",
                          genome=Genome(strategy_id="example_ma_golden_cross", params={}, max_positions=5),
                          status=status, listed=listed, initial_capital=30000.0))


def _purge(env, ids):
    return env.client.post("/api/models/purge_archived", json={"ids": ids})


def test_deletes_only_archived_unlisted_and_reports_skips(env):
    _save(env.store, "m_arch00001", status="archived")
    _save(env.store, "m_arch00002", status="archived")
    _save(env.store, "m_live00001", status="active", listed=True)
    _save(env.store, "m_cand00001", status="candidate")
    r = _purge(env, ["m_arch00001", "m_arch00002", "m_live00001", "m_cand00001", "m_gone00001"])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["deleted"] == 2 and d["skipped"] == 3
    assert env.store.get("m_arch00001") is None and env.store.get("m_arch00002") is None
    assert env.store.get("m_live00001") is not None, "在架模型绝不能被批量删除误伤"
    assert env.store.get("m_cand00001") is not None
    reasons = {s["id"]: s["reason"] for s in d["skipped_models"]}
    assert "不存在" in reasons["m_gone00001"] and "未删除" in reasons["m_live00001"]


def test_archived_but_still_listed_is_not_deleted(env):
    _save(env.store, "m_odd000001", status="archived", listed=True)
    assert _purge(env, ["m_odd000001"]).json()["deleted"] == 0
    assert env.store.get("m_odd000001") is not None


def test_duplicate_ids_counted_once_and_empty_list_rejected(env):
    _save(env.store, "m_arch00003", status="archived")
    assert _purge(env, ["m_arch00003", "m_arch00003"]).json()["deleted"] == 1
    assert _purge(env, []).status_code == 422, "空列表不是「全部」, 必须拒绝"


def test_illegal_id_is_skipped_not_crash(env):
    d = _purge(env, ["../etc/passwd"]).json()
    assert d["deleted"] == 0 and d["skipped"] == 1
