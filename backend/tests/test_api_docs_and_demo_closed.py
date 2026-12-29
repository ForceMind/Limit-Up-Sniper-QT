from __future__ import annotations

from fastapi.testclient import TestClient

from app import main
from app.config import settings


def test_docs_routes_absent_by_default():
    assert settings.enable_api_docs is False and settings.enable_demo_endpoints is False
    c = TestClient(main.app)
    for path in ("/openapi.json", "/docs", "/redoc"):
        r = c.get(path)

        assert "application/json" not in r.headers.get("content-type", ""), path
        assert '"paths"' not in r.text and "swagger" not in r.text.lower() and "redoc" not in r.text.lower().replace("/redoc", ""), path
    assert not any(getattr(r, "path", "") in ("/openapi.json", "/docs", "/redoc") for r in main.app.routes)


def test_docs_not_in_auth_whitelist():
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert path not in main._AUTH_WHITELIST_EXACT


def test_demo_seed_is_404_by_default_and_writes_nothing(tmp_path, monkeypatch):
    import pytest
    from fastapi import HTTPException

    from app.api import alerts as alerts_api
    from app.services import alert_store

    wrote = []
    monkeypatch.setattr(alert_store, "append_many", lambda *a, **k: wrote.append(1))
    with pytest.raises(HTTPException) as ei:
        alerts_api.seed_demo_alerts(object(), count=3, recent=True)
    assert ei.value.status_code == 404
    assert not wrote


def test_demo_seed_works_when_enabled(tmp_path, monkeypatch):
    from app.api import alerts as alerts_api
    from app.services import alert_store

    monkeypatch.setattr(settings, "enable_demo_endpoints", True)
    wrote = []
    monkeypatch.setattr(alert_store, "append_many", lambda d, ev: wrote.extend(ev))
    monkeypatch.setattr(alerts_api, "_data_dir", lambda request: tmp_path)
    req = type("R", (), {"app": type("A", (), {"state": type("S", (), {})()})()})()
    out = alerts_api.seed_demo_alerts(req, count=3, recent=True)
    assert out["generated"] == 3 and len(wrote) == 3
