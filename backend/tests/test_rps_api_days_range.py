from __future__ import annotations

import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import rps as rps_api


def _client():
    app = FastAPI()
    app.include_router(rps_api.router)
    app.state.repo = types.SimpleNamespace()
    return TestClient(app)


def test_rotation_and_rotation_stages_accept_same_min_days(monkeypatch):
    from app.services import rps_rotation as rr
    monkeypatch.setattr(rr, "build_rps_rotation",
                        lambda repo, days=20: {"dates": [], "columns": {}, "concept_count": 0})
    monkeypatch.setattr(rr, "classify_rotation_stages",
                        lambda repo, days, limit: {"as_of": None, "ref_date": None,
                                                    "stages": {}, "concept_count": 0})
    c = _client()
    for days in (7, 8, 9, 10):
        r1 = c.get(f"/api/rps/rotation?days={days}")
        r2 = c.get(f"/api/rps/rotation_stages?days={days}")
        assert r1.status_code == 200, f"days={days}: /rotation 应该接受"
        assert r2.status_code == 200, f"days={days}: /rotation_stages 应该接受(前端滑块允许拖到这里)"


def test_below_min_rejected_by_both():
    c = _client()
    assert c.get("/api/rps/rotation?days=6").status_code == 422
    assert c.get("/api/rps/rotation_stages?days=6").status_code == 422
