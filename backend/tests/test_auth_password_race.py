from __future__ import annotations

import threading


def _setup(tmp_path, monkeypatch):
    from app.services import auth
    monkeypatch.setattr(auth, "_path", lambda: tmp_path / "auth.json")
    monkeypatch.setattr(auth, "_sessions", {}, raising=False)
    monkeypatch.setattr(auth, "_cred_generation", 0, raising=False)
    return auth


def test_normal_login_and_password_change(tmp_path, monkeypatch):
    """基线: 正常登录签发会话; 改密后旧密码失败、新密码成功、旧会话失效。"""
    auth = _setup(tmp_path, monkeypatch)
    auth.set_password("oldpass1")
    tok = auth.verify_and_create_session("oldpass1")
    assert tok and auth.is_valid_session(tok)
    auth.set_password("newpass2")
    assert not auth.is_valid_session(tok)
    assert auth.verify_and_create_session("oldpass1") is None
    assert auth.verify_and_create_session("newpass2")


def test_old_password_cannot_create_session_after_change(tmp_path, monkeypatch):
    """核心竞态: 旧密码校验进行中改密 → 旧密码不得签发会话(CAS 复检代次)。"""
    auth = _setup(tmp_path, monkeypatch)
    auth.set_password("oldpass1")

    verifying = threading.Event()
    proceed = threading.Event()
    real_verify = auth._verify_password

    def _slow_verify(pw, salt, h):
        verifying.set()
        proceed.wait(3)
        return real_verify(pw, salt, h)

    monkeypatch.setattr(auth, "_verify_password", _slow_verify)

    result: dict = {}

    def _login():
        result["token"] = auth.verify_and_create_session("oldpass1")

    t = threading.Thread(target=_login)
    t.start()
    assert verifying.wait(3), "校验未进入"
    auth.set_password("newpass2")
    proceed.set()
    t.join(5)

    assert result.get("token") is None, "旧密码在改密后竟签发了会话(竞态未修)"
