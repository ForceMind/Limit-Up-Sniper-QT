from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.auth import COOKIE_NAME, FRONT_COOKIE_NAME


@pytest.fixture
def client(tmp_path, monkeypatch):
    '**不用** `with TestClient(app) as c:`'
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app
    app.state.repo = KlineRepository(DataStore(tmp_path))

    from app.services import auth as auth_service
    auth_service.set_password("admin-pw-123456")

    yield TestClient(app)


def _register(client, username="alice", password="secret123"):
    from app.api import auth as auth_api
    cap = client.get("/api/auth/captcha").json()
    ans, _exp = auth_api._captcha_store[cap["captcha_id"]]
    return client.post("/api/auth/register", json={
        "username": username, "password": password,
        "captcha_id": cap["captcha_id"], "captcha_answer": str(ans),
    })


def test_register_sets_httponly_cookie_and_no_token_in_body(client):
    res = _register(client)
    assert res.status_code == 200
    body = res.json()
    assert body.get("ok") is True and body.get("username") == "alice"
    assert "token" not in body, "响应体里还有明文 token —— 存不存 localStorage 都没意义了"

    set_cookie = res.headers.get("set-cookie", "")
    assert FRONT_COOKIE_NAME in set_cookie
    assert "httponly" in set_cookie.lower(), "cookie 不是 httpOnly, JS 仍能读到"


def test_login_sets_httponly_cookie_and_no_token_in_body(client):
    _register(client, "bob", "secret123")
    res = client.post("/api/auth/login", json={
        "scope": "frontend", "username": "bob", "password": "secret123",
    })
    assert res.status_code == 200
    body = res.json()
    assert "token" not in body
    assert FRONT_COOKIE_NAME in res.headers.get("set-cookie", "")


def test_cookie_is_recognized_by_middleware(client):
    """登录后不带 Authorization 头, 只靠浏览器自动带的 cookie 也要能访问用户端接口。"""
    _register(client, "carol", "secret123")
    res = client.get("/api/front/profile")
    assert res.status_code == 200, f"cookie 没被中间件识别: {res.status_code} {res.text[:200]}"


def test_bearer_header_still_works_for_compat(client, tmp_path):
    """兼容路径: 老客户端仍手拼 Authorization 头, 服务端仍要认。"""
    from app.services import frontend_users
    result = frontend_users.register(str(tmp_path), "dave", "secret123")
    assert result["status"] == "ok"
    res = client.get("/api/front/profile",
                     headers={"Authorization": f"Bearer {result['token']}"})
    assert res.status_code == 200


def test_logout_clears_cookie_and_revokes_token(client):
    _register(client, "erin", "secret123")
    res = client.post("/api/auth/logout")
    assert res.status_code == 200
    set_cookie = res.headers.get("set-cookie", "")
    assert FRONT_COOKIE_NAME in set_cookie

    assert "max-age=0" in set_cookie.lower() or "1970" in set_cookie


    res2 = client.get("/api/front/profile")
    assert res2.status_code == 401, (
        f"登出后旧 cookie 仍能访问用户端接口: {res2.status_code} {res2.text[:150]}")


def test_logout_revokes_lowercase_bearer_header_token(client, tmp_path):

    from app.services import frontend_users
    result = frontend_users.register(str(tmp_path), "frank", "secret123")
    token = result["token"]

    res = client.get("/api/front/profile", headers={"Authorization": f"bearer {token}"})
    assert res.status_code == 200, "小写bearer应能正常鉴权(中间件本就大小写不敏感)"

    res_logout = client.post("/api/auth/logout", headers={"Authorization": f"bearer {token}"})
    assert res_logout.status_code == 200

    res_after = client.get("/api/front/profile", headers={"Authorization": f"bearer {token}"})
    assert res_after.status_code == 401, (
        f"登出报成功, 但小写bearer token仍然有效: {res_after.status_code}")


def test_mutation_case_sensitive_bearer_match_would_leave_token_valid(tmp_path):
    """变异: 用修复前的精确匹配"Bearer "(不做 .lower()), 小写请求头必须复现
    "撤销不到token"的漏洞, 证明上面的用例测到了这次修复的点子上。"""
    from app.services import frontend_users
    result = frontend_users.register(str(tmp_path), "grace", "secret123")
    token = result["token"]
    authz = f"bearer {token}"

    front_tokens = []
    if authz.startswith("Bearer "):
        _hdr_tok = authz[7:].strip()
        if _hdr_tok:
            front_tokens.append(_hdr_tok)
    assert front_tokens == [], "还原的修复前写法必须复现'小写bearer撤销不到', 否则本用例没测到点子上"

    front_tokens_fixed = []
    if authz.lower().startswith("bearer "):
        _hdr_tok = authz[7:].strip()
        if _hdr_tok:
            front_tokens_fixed.append(_hdr_tok)
    assert front_tokens_fixed == [token]


def test_two_login_domains_use_different_cookie_names():
    """管理域与用户域 cookie 名必须不同 —— 合用一个会让退管理端意外带走用户端会话。"""
    assert COOKIE_NAME != FRONT_COOKIE_NAME


def test_legacy_bearer_token_upgrades_to_cookie(client, tmp_path):
    '升级前已登录的用户: 老 token 换 cookie, 无需重新登录'
    from app.services import frontend_users
    reg = frontend_users.register(str(tmp_path), "legacy_user", "secret123")
    assert reg["status"] == "ok"
    old_token = reg["token"]

    res = client.post("/api/auth/session/upgrade",
                      headers={"Authorization": f"Bearer {old_token}"})
    assert res.status_code == 200, res.text
    assert res.json()["username"] == "legacy_user"
    assert FRONT_COOKIE_NAME in res.headers.get("set-cookie", "")
    assert "httponly" in res.headers.get("set-cookie", "").lower()


    res2 = client.get("/api/front/profile")
    assert res2.status_code == 200, f"升级后仍访问不了: {res2.status_code} {res2.text[:150]}"


def test_upgrade_rejects_invalid_token(client):
    """无效/过期 token 不给 cookie —— 否则等于凭空发一张会话票。"""
    res = client.post("/api/auth/session/upgrade",
                      headers={"Authorization": "Bearer not-a-real-token"})
    assert res.status_code == 401
    assert FRONT_COOKIE_NAME not in res.headers.get("set-cookie", "")


def test_upgrade_requires_bearer_header(client):
    res = client.post("/api/auth/session/upgrade")
    assert res.status_code == 401


def test_sliding_renewal_also_refreshes_cookie(client, tmp_path, monkeypatch):
    '服务端滑动续期时, cookie 的 Max-Age 也必须同步前滚'
    import time

    from app.services import frontend_users
    reg = frontend_users.register(str(tmp_path), "slider", "secret123")
    tok = reg["token"]

    data = frontend_users._load(str(tmp_path))
    data["tokens"][tok]["ts"] = time.time() - 2 * 86400
    frontend_users._save(str(tmp_path), data)

    client.cookies.set(FRONT_COOKIE_NAME, tok)
    res = client.get("/api/front/profile")
    assert res.status_code == 200
    assert FRONT_COOKIE_NAME in res.headers.get("set-cookie", ""), (
        "服务端续期了但没回写 cookie —— 浏览器仍按登录那天起算 7 天过期")


def test_explicit_bearer_wins_over_ambient_cookie(client, tmp_path):

    from app.services import frontend_users
    a = frontend_users.register(str(tmp_path), "user_a", "secret123")["token"]
    b = frontend_users.register(str(tmp_path), "user_b", "secret123")["token"]
    client.cookies.set(FRONT_COOKIE_NAME, b)
    res = client.get("/api/front/profile", headers={"Authorization": f"Bearer {a}"})
    assert res.status_code == 200
    assert res.json().get("nickname") == "user_a", (
        f"显式 Bearer 被 cookie 压过, 身份认错了: {res.json()}")


def test_logout_revokes_both_cookie_and_header_tokens(client, tmp_path):

    from app.services import frontend_users
    t_cookie = frontend_users.register(str(tmp_path), "dual", "secret123")["token"]
    t_hdr = frontend_users.login(str(tmp_path), "dual", "secret123")["token"]
    assert t_cookie != t_hdr, "用例前提: login 每次新签 token 且旧的仍有效"

    client.cookies.set(FRONT_COOKIE_NAME, t_cookie)
    res = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {t_hdr}"})
    assert res.status_code == 200
    assert frontend_users.verify_token(str(tmp_path), t_cookie) is None, "cookie 里的没撤"
    assert frontend_users.verify_token(str(tmp_path), t_hdr) is None, (
        "Authorization 头里的那个没撤 —— 老标签页在剩余 TTL 内仍能以该用户身份操作")


def test_admin_path_with_only_front_cookie_returns_401_not_403(client, tmp_path):

    from app.services import frontend_users
    tok = frontend_users.register(str(tmp_path), "both_domains", "secret123")["token"]
    client.cookies.set(FRONT_COOKIE_NAME, tok)
    res = client.get("/api/data/status")
    assert res.status_code == 401, (
        f"应按未登录处理(401)以便管理端跳登录页, 实际 {res.status_code} {res.text[:150]}")
