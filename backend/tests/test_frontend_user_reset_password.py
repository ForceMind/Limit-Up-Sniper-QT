"""后台重置前端用户密码(自定义/随机)回归 + 重置吊销 token。"""
from __future__ import annotations

from app.services import frontend_users as fu


def _reg_login(tmp_path):
    fu.register(str(tmp_path), "bob", "oldpass1", ip="1.1.1.1")
    return fu.login(str(tmp_path), "bob", "oldpass1", ip="1.1.1.1", ua="t")["token"]


def test_reset_custom_password(tmp_path):
    tok = _reg_login(tmp_path)
    r = fu.set_password(str(tmp_path), "bob", "newpass2")
    assert r["status"] == "ok" and r["generated"] is False and r["password"] == ""
    assert fu.verify_token(str(tmp_path), tok) is None
    assert fu.login(str(tmp_path), "bob", "oldpass1")["status"] == "error"
    assert fu.login(str(tmp_path), "bob", "newpass2")["status"] == "ok"


def test_reset_random_password(tmp_path):
    _reg_login(tmp_path)
    r = fu.set_password(str(tmp_path), "bob", None)
    assert r["status"] == "ok" and r["generated"] is True
    assert len(r["password"]) == 10
    assert fu.login(str(tmp_path), "bob", r["password"])["status"] == "ok"


def test_reset_rejects_short_and_missing_user(tmp_path):
    _reg_login(tmp_path)
    assert fu.set_password(str(tmp_path), "bob", "123")["status"] == "error"
    assert fu.set_password(str(tmp_path), "ghost", "whatever9")["status"] == "error"
