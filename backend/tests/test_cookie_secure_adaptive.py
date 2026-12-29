from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api import auth as auth_api


def _req(*, scheme="http", peer="127.0.0.1", headers=None):
    """造一个够用的假 Request(只需要 client.host / headers / url.scheme)。"""
    return SimpleNamespace(
        client=SimpleNamespace(host=peer),
        headers=headers or {},
        url=SimpleNamespace(scheme=scheme),
    )


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv("COOKIE_SECURE", raising=False)


@pytest.mark.parametrize("val", ["1", "true", "TRUE", "yes", "on"])
def test_explicit_true_always_secure(monkeypatch, val):
    monkeypatch.setenv("COOKIE_SECURE", val)
    assert auth_api._cookie_secure(_req(scheme="http")) is True


@pytest.mark.parametrize("val", ["0", "false", "no", "off"])
def test_explicit_false_never_secure(monkeypatch, val):
    monkeypatch.setenv("COOKIE_SECURE", val)
    assert auth_api._cookie_secure(_req(scheme="https")) is False


def test_plain_http_does_not_get_secure_flag():

    assert auth_api._cookie_secure(_req(scheme="http")) is False


def test_direct_https_gets_secure_flag():
    assert auth_api._cookie_secure(_req(scheme="https")) is True


def test_trusted_proxy_forwarding_https_gets_secure_flag(monkeypatch):

    monkeypatch.setattr(auth_api, "_TRUSTED_PROXIES", auth_api._parse_trusted_proxies())
    r = _req(scheme="http", peer="127.0.0.1",
             headers={"x-forwarded-for": "203.0.113.9", "x-forwarded-proto": "https"})
    assert auth_api._cookie_secure(r) is True


def test_trusted_proxy_forwarding_http_does_not_get_secure_flag():
    """经可信代理但用户那端是 http —— 正是手机踩到的那条路径。"""
    r = _req(scheme="http", peer="127.0.0.1",
             headers={"x-forwarded-for": "203.0.113.9", "x-forwarded-proto": "http"})
    assert auth_api._cookie_secure(r) is False


def test_xfp_with_multiple_hops_takes_the_client_side_one():
    """XFP 可能是 "https, http" 这种链 —— 取最左(离客户端最近的那一跳)。"""
    r = _req(scheme="http", peer="127.0.0.1",
             headers={"x-forwarded-for": "203.0.113.9", "x-forwarded-proto": "https, http"})
    assert auth_api._cookie_secure(r) is True


def test_untrusted_peer_cannot_forge_https_via_xfp():
    '公网直连方自己加 X-Forwarded-Proto: https'
    r = _req(scheme="http", peer="203.0.113.66",
             headers={"x-forwarded-proto": "https"})
    assert auth_api._cookie_secure(r) is False


def test_no_request_falls_back_to_not_secure():
    """拿不到 request 时按"可用性优先"处理(与开 Secure 之前的历史行为一致)。"""
    assert auth_api._cookie_secure(None) is False


def test_broken_request_object_does_not_break_login():
    """协议判定内部出错时不能让登录整个不可用 —— 降级成不加 Secure, 不是抛异常。"""
    class _Boom:
        @property
        def client(self):
            raise RuntimeError("模拟异常")
        headers: dict = {}
        url = SimpleNamespace(scheme="http")
    assert auth_api._cookie_secure(_Boom()) is False


def test_every_set_cookie_site_passes_the_request():
    """源码棘轮: `_cookie_secure()` 不带 request 调用 = 退回"永远不加 Secure",
    https 用户的保护会静默消失。"""
    import inspect
    import re

    from app import main as main_mod
    for mod in (auth_api, main_mod):
        src = inspect.getsource(mod)

        bad = [m for m in re.findall(r"_cookie_secure\((.*?)\)", src)
               if m.strip() == ""]
        assert not bad, f"{mod.__name__} 里有不传 request 的 _cookie_secure() 调用"
