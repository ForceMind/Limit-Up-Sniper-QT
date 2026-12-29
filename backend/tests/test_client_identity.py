from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest


@pytest.fixture()
def auth_mod(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1,::1,10.0.0.0/8")
    monkeypatch.setenv("TRUST_CF_CONNECTING_IP", "1")
    import app.api.auth as A
    importlib.reload(A)
    yield A

    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    monkeypatch.delenv("TRUST_CF_CONNECTING_IP", raising=False)
    importlib.reload(A)


def _req(peer, xff=None, cf=None):
    h = {}
    if xff is not None:
        h["x-forwarded-for"] = xff
    if cf is not None:
        h["cf-connecting-ip"] = cf
    return SimpleNamespace(client=SimpleNamespace(host=peer),
                           headers=SimpleNamespace(get=lambda k, d="": h.get(k, d)))


def test_direct_public_ignores_no_headers(auth_mod):
    i = auth_mod.client_identity(_req("8.8.8.8"))
    assert i.client_ip == "8.8.8.8" and i.forwarded is False


def test_public_spoofed_xff_ignored(auth_mod):

    i = auth_mod.client_identity(_req("8.8.8.8", xff="127.0.0.1"))
    assert i.client_ip == "8.8.8.8"
    assert auth_mod._is_direct_local(_req("8.8.8.8", xff="127.0.0.1")) is False


def test_trusted_proxy_right_to_left(auth_mod):
    i = auth_mod.client_identity(_req("127.0.0.1", xff="1.2.3.4, 10.0.0.5"))
    assert i.client_ip == "1.2.3.4" and i.forwarded is True


def test_attacker_leftmost_spoof_defeated(auth_mod):

    i = auth_mod.client_identity(_req("127.0.0.1", xff="127.0.0.1, 9.9.9.9"))
    assert i.client_ip == "9.9.9.9"


def test_cf_connecting_ip(auth_mod):
    i = auth_mod.client_identity(_req("127.0.0.1", cf="5.6.7.8", xff="0.0.0.0"))
    assert i.client_ip == "5.6.7.8"


def test_setup_gate_loopback_direct_only(auth_mod):
    assert auth_mod._is_direct_local(_req("127.0.0.1")) is True
    assert auth_mod._is_direct_local(_req("127.0.0.1", xff="8.8.8.8")) is False
    assert auth_mod._is_direct_local(_req("192.168.1.5")) is False


def test_default_trusts_loopback_only(monkeypatch):

    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    monkeypatch.delenv("TRUST_CF_CONNECTING_IP", raising=False)
    import app.api.auth as A
    importlib.reload(A)
    i = A.client_identity(_req("172.18.0.1", xff="1.2.3.4"))
    assert i.client_ip == "172.18.0.1" and i.forwarded is False
    importlib.reload(A)
