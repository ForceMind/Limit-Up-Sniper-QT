"""G4: AI 策略配置管理员端点 —— generate 预览 + save 落地(裸app挂路由, 绕auth测编排)。"""
from __future__ import annotations

import types
from pathlib import Path

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import strategy as strat_api
from app.strategy.engine import StrategyEngine
from app.strategy.strategy_instances import register_instances

_BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"


@pytest.fixture
def client(tmp_path, monkeypatch):
    eng = StrategyEngine(
        enriched_loader=lambda _d: pl.DataFrame(),
        strategy_dirs=[_BUILTIN_DIR],
        extra_loader=lambda e: register_instances(e, tmp_path),
    )
    app = FastAPI()
    app.include_router(strat_api.router)
    app.state.strategy_engine = eng
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))

    monkeypatch.setattr(strat_api, "_latest_date", lambda _req: None)
    return TestClient(app), eng


def _valid_cfg():
    return {
        "name": "均线测试",
        "base_id": "example_ma_golden_cross",
        "params": {"vol_ratio_min": 1.0},
        "basic_filter": {"exclude_st": True},
        "scoring": {"turnover_rate": 0.6, "change_pct": 0.4},
        "limit": 30,
        "risk": {"stop_loss": -0.06, "max_hold_days": 5},
    }


def test_save_valid_creates_instance(client):
    c, eng = client
    r = c.post("/api/strategies/ai/config/save",
               json={"strategy_id": "ai_ht_v1", "config": _valid_cfg()})
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "ai_ht_v1"
    assert eng.has("ai_ht_v1")


def test_save_invalid_config_rejected(client):
    c, _ = client
    bad = _valid_cfg()
    bad["params"] = {"not_a_param": 1}
    r = c.post("/api/strategies/ai/config/save",
               json={"strategy_id": "ai_bad", "config": bad})
    assert r.status_code == 400
    assert "校验" in r.text


def test_save_duplicate_id_conflict(client):
    c, _ = client
    body = {"strategy_id": "ai_dup", "config": _valid_cfg()}
    assert c.post("/api/strategies/ai/config/save", json=body).status_code == 200
    r2 = c.post("/api/strategies/ai/config/save", json=body)
    assert r2.status_code == 409


def test_save_bad_strategy_id_422(client):
    c, _ = client
    r = c.post("/api/strategies/ai/config/save",
               json={"strategy_id": "Bad Id!", "config": _valid_cfg()})
    assert r.status_code == 422


def test_generate_preview(client, monkeypatch):
    c, _ = client

    async def _fake_gen(engine, prompt, *, data_dir=None):
        return _valid_cfg() | {"base_id": "example_ma_golden_cross"}

    monkeypatch.setattr(strat_api, "generate_strategy_config", _fake_gen)
    r = c.post("/api/strategies/ai/config/generate", json={"prompt": "均线"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is True and "config" in body


def test_refine_preview(client, monkeypatch):
    c, _ = client

    async def _fake_refine(engine, config, instruction, *, data_dir=None):
        out = dict(config)
        out["risk"] = {"stop_loss": -0.05, "max_hold_days": 5}
        return out

    monkeypatch.setattr(strat_api, "refine_strategy_config", _fake_refine)
    r = c.post("/api/strategies/ai/config/refine",
               json={"config": _valid_cfg(), "instruction": "把止损改成-5%"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is True
    assert body["config"]["risk"]["stop_loss"] == -0.05


def test_delete_ai_instance(client):
    c, eng = client
    c.post("/api/strategies/ai/config/save",
           json={"strategy_id": "ai_del", "config": _valid_cfg()})
    assert eng.has("ai_del")
    r = c.request("DELETE", "/api/strategies/ai_del")
    assert r.status_code == 200
    assert not eng.has("ai_del")
