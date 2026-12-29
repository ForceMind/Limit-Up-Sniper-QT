'评审R5 #4 回归: 限流按认证域隔离 + 注册验证码/速率/全局容量'
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api import auth as auth_api


@pytest.fixture(autouse=True)
def _clean_counters(monkeypatch):
    monkeypatch.setattr(auth_api, "_fail_counter", {})
    monkeypatch.setattr(auth_api, "_captcha_store", {})


def test_frontend_success_does_not_clear_admin_fails():
    """核心攻击链: 前端域登录成功不得清掉管理域的猜密码计数。"""
    ip = "9.9.9.9"
    for _ in range(auth_api._MAX_FAILS - 1):
        auth_api._record_login_fail(ip, scope="admin")
    auth_api._clear_login_fails(ip, scope="front")
    auth_api._record_login_fail(ip, scope="admin")
    with pytest.raises(HTTPException) as e:
        auth_api._check_login_rate_limit(ip, scope="admin")
    assert e.value.status_code == 429, "管理域计数被跨域清零(攻击链未修)"


def test_scopes_are_isolated():
    """admin 锁定不影响 front/reg 域(误伤隔离)。"""
    ip = "8.8.8.8"
    for _ in range(auth_api._MAX_FAILS):
        auth_api._record_login_fail(ip, scope="admin")
    with pytest.raises(HTTPException):
        auth_api._check_login_rate_limit(ip, scope="admin")
    auth_api._check_login_rate_limit(ip, scope="front")
    auth_api._check_login_rate_limit(ip, scope="reg")


def test_captcha_verify_one_time_and_wrong():
    cid, question = auth_api._captcha_new()

    left = question.replace("= ?", "").strip()
    a, op, b = left.split()
    answer = int(a) + int(b) if op == "+" else int(a) - int(b)
    assert auth_api._captcha_verify(cid, str(answer)) is True
    assert auth_api._captcha_verify(cid, str(answer)) is False
    cid2, _ = auth_api._captcha_new()
    assert auth_api._captcha_verify(cid2, "99999") is False
    assert auth_api._captcha_verify("no-such-id", "1") is False


def test_captcha_expired(monkeypatch):
    cid, _ = auth_api._captcha_new()
    ans, _exp = auth_api._captcha_store[cid]
    auth_api._captcha_store[cid] = (ans, 0.0)
    assert auth_api._captcha_verify(cid, str(ans)) is False


def test_captcha_store_capacity_bounded():
    """恶意刷题不能撑爆内存: 存量始终 ≤ _CAPTCHA_MAX。"""
    for _ in range(auth_api._CAPTCHA_MAX + 50):
        auth_api._captcha_new()
    assert len(auth_api._captcha_store) <= auth_api._CAPTCHA_MAX


def test_register_capacity_cap(tmp_path, monkeypatch):

    from app.services import frontend_users as fu

    monkeypatch.setenv("MAX_FRONTEND_USERS", "2")
    assert fu.register(str(tmp_path), "user1", "pass123456")["status"] == "ok"
    assert fu.register(str(tmp_path), "user2", "pass123456")["status"] == "ok"
    r3 = fu.register(str(tmp_path), "user3", "pass123456")
    assert r3["status"] == "error"
    assert "上限" in r3["reason"]


def test_lock_expiry_resets_counter(monkeypatch):

    ip = "7.7.7.7"
    key = auth_api._rl_key(ip, "admin")

    for _ in range(auth_api._MAX_FAILS):
        auth_api._record_login_fail(ip, scope="admin")
    with pytest.raises(HTTPException):
        auth_api._check_login_rate_limit(ip, scope="admin")


    count, until = auth_api._fail_counter[key]
    auth_api._fail_counter[key] = (count, until - auth_api._LOCK_SECONDS - 1)
    auth_api._check_login_rate_limit(ip, scope="admin")


    auth_api._record_login_fail(ip, scope="admin")
    assert auth_api._fail_counter[key][0] == 1, "锁定到期后计数没归零"
    auth_api._check_login_rate_limit(ip, scope="admin")


    for _ in range(auth_api._MAX_FAILS - 2):
        auth_api._record_login_fail(ip, scope="admin")
        auth_api._check_login_rate_limit(ip, scope="admin")
    auth_api._record_login_fail(ip, scope="admin")
    with pytest.raises(HTTPException):
        auth_api._check_login_rate_limit(ip, scope="admin")
