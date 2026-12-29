'流式缓存(复盘/财务): 命中即续期、force_refresh 绕过、generated_at 是初次生成时间'
from __future__ import annotations

import pytest

from app.services import ai_cache, ai_provider

_MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


@pytest.fixture(autouse=True)
def _model(monkeypatch):
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    monkeypatch.setattr(ai_provider, "is_codex_cli_provider", lambda: False)


def test_hit_touches_ttl_but_keeps_created_at(tmp_path, monkeypatch):
    """命中续期: ts 前移, 但 created_at(初次生成时间)不变。

    前端"生成于 XX:XX"必须显示**初次**生成时间; 显示成最后命中时间会让用户以为刚算过。
    """
    dd = str(tmp_path)
    ai_provider.stream_cache_store(dd, _MSGS, "正文", function="AI大盘复盘")
    e1 = ai_cache.get_stream_entry(dd, "m", _MSGS, touch=False)
    born = e1["created_at"]


    import json
    p = ai_cache._path(dd, ai_cache._key("m", _MSGS))
    d = json.loads(p.read_text(encoding="utf-8"))
    d["ts"] = born - 100
    d["created_at"] = born - 100
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

    hit = ai_cache.get_stream_entry(dd, "m", _MSGS, touch=True)
    assert hit is not None
    assert hit["created_at"] == born - 100, "命中续期把 created_at 也改了 → 前端会显示错的生成时间"
    after = json.loads(p.read_text(encoding="utf-8"))
    assert after["ts"] > born - 100, "命中没有续期 ts"
    assert after["created_at"] == born - 100, "落盘的 created_at 被续期覆盖了"


def test_expired_beyond_ttl_is_miss(tmp_path):
    dd = str(tmp_path)
    ai_provider.stream_cache_store(dd, _MSGS, "正文", function="AI财务分析")
    import json
    p = ai_cache._path(dd, ai_cache._key("m", _MSGS))
    d = json.loads(p.read_text(encoding="utf-8"))
    d["ts"] = d["ts"] - (ai_cache.STREAM_TTL + 10)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert ai_cache.get_stream_entry(dd, "m", _MSGS) is None


def test_force_refresh_bypasses_lookup(tmp_path):
    dd = str(tmp_path)
    ai_provider.stream_cache_store(dd, _MSGS, "正文", function="AI大盘复盘")
    assert ai_provider.stream_cache_lookup(dd, _MSGS) is not None
    assert ai_provider.stream_cache_lookup(dd, _MSGS, force_refresh=True) is None, (
        "force_refresh 没有绕过缓存 —— 重新分析按钮会失效")


def test_different_input_is_a_miss(tmp_path):
    """输入变了(prompt 变)就命不中 —— 这正是"输入相同才复用"的实现方式。"""
    dd = str(tmp_path)
    ai_provider.stream_cache_store(dd, _MSGS, "正文", function="AI财务分析")
    other = [{"role": "system", "content": "s"}, {"role": "user", "content": "u2"}]
    assert ai_provider.stream_cache_lookup(dd, other) is None


def test_codex_provider_never_caches(tmp_path, monkeypatch):

    monkeypatch.setattr(ai_provider, "is_codex_cli_provider", lambda: True)
    dd = str(tmp_path)
    ai_provider.stream_cache_store(dd, _MSGS, "正文", function="x")
    assert ai_provider.stream_cache_lookup(dd, _MSGS) is None
