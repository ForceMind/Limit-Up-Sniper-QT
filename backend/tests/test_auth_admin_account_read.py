from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.services import auth as auth_service


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth_service, "_path", lambda: tmp_path / "auth.json")
    monkeypatch.setattr(auth_service, "_sessions", {}, raising=False)
    monkeypatch.setattr(auth_service, "_cred_generation", 0, raising=False)
    app = FastAPI()
    app.include_router(auth_api.router)
    return TestClient(app)


def test_read_requires_session(client):
    """没登录就来读 → 401, 不能泄露用户名。"""
    auth_service.set_password("pw123456")
    auth_service.set_admin_username("laoban")

    r = client.get("/api/auth/admin-account")

    assert r.status_code == 401
    assert "laoban" not in r.text


def test_read_returns_saved_username(client):
    """登录后能读回真实用户名(而不是写死的 admin)。"""
    auth_service.set_password("pw123456")
    auth_service.set_admin_username("laoban")
    tok = auth_service.verify_and_create_session("pw123456", username="laoban")
    client.cookies.set(auth_api.COOKIE_NAME, tok)

    r = client.get("/api/auth/admin-account")

    assert r.status_code == 200
    assert r.json()["username"] == "laoban"


def test_read_defaults_to_admin_when_never_set(client):
    """从没改过名字 → 缺省 admin(保持既有行为)。"""
    auth_service.set_password("pw123456")
    tok = auth_service.verify_and_create_session("pw123456")
    client.cookies.set(auth_api.COOKIE_NAME, tok)

    r = client.get("/api/auth/admin-account")

    assert r.status_code == 200
    assert r.json()["username"] == "admin"


def test_read_reflects_rename(client):
    '改名之后立刻能读到新名字'
    auth_service.set_password("pw123456")
    tok = auth_service.verify_and_create_session("pw123456")
    client.cookies.set(auth_api.COOKIE_NAME, tok)

    client.post("/api/auth/admin-account",
                json={"username": "laoban", "new_password": "",
                      "current_password": "pw123456"})

    assert client.get("/api/auth/admin-account").json()["username"] == "laoban"
