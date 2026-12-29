from __future__ import annotations

from pathlib import Path

from app.api.compat import _app_version

_INDEX = Path(__file__).resolve().parent.parent / "user_frontend" / "index.html"


def _inject(version: str) -> str:
    """复现 main.py 的注入(单一真源: 同一个 replace)。"""
    return _INDEX.read_text(encoding="utf-8").replace("%%APP_VERSION%%", version)


def test_injection_sets_value_and_keeps_identifier():
    out = _inject("9.9.9")

    assert 'window.__APP_VERSION__ = "9.9.9"' in out

    assert "window.9.9.9" not in out

    assert "%%APP_VERSION%%" not in out


def test_sentinel_survives_replace():
    """哨兵用字符串拼接躲开 replace, 否则注入后哨兵==版本→永不刷新。"""
    out = _inject("9.9.9")
    assert "'%%APP_' + 'VERSION%%'" in out


def test_placeholder_present_in_source():
    """源文件必须含占位符, 否则 main.py 注入无处可替换。"""
    src = _INDEX.read_text(encoding="utf-8")
    assert 'window.__APP_VERSION__ = "%%APP_VERSION%%"' in src


def test_app_version_nonempty():
    from app import __version__
    assert _app_version() == __version__ and _app_version()
