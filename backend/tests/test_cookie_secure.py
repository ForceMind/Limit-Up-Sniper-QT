'会话 Cookie Secure 由 COOKIE_SECURE 环境变量驱动(容器硬化)'
from __future__ import annotations

import pytest

from app.api.auth import _cookie_secure


@pytest.mark.parametrize("val,expected", [
    ("true", True), ("True", True), ("1", True), ("yes", True), ("on", True),
    ("false", False), ("0", False), ("no", False), ("", False), ("  TRUE  ", True),
])
def test_cookie_secure_parsing(monkeypatch, val, expected):
    monkeypatch.setenv("COOKIE_SECURE", val)
    assert _cookie_secure() is expected


def test_cookie_secure_default_false(monkeypatch):
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    assert _cookie_secure() is False
