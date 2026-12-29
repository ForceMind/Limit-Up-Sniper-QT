'思考吃光预算时自动降级重试'
from __future__ import annotations

import logging

import pytest

from app.services import ai_provider


class _Boom(Exception):
    pass


@pytest.mark.parametrize("msg,expect", [
    ("AI 只返回了思考内容、没有正文(2002 个 chunk, finish_reason=['length'])", True),

    ("AI 只返回了思考内容、没有正文(10 个 chunk, finish_reason=['stop'])", False),
    ("AI 未返回任何文本(chat 口径, 3 个 chunk, finish_reason=['stop'])", False),
    ("Connection reset by peer", False),
    ("401 Unauthorized", False),
    ("rate limit exceeded", False),
])
def test_stream_failure_predicate_is_narrow(msg, expect):
    assert ai_provider._is_thinking_budget_failure(_Boom(msg)) is expect


@pytest.mark.parametrize("msg,expect", [
    ("AI 只返回了思考内容、没有正文(finish_reason=length): 推理模型的正文在…", True),
    ("AI 只返回了思考内容、没有正文(finish_reason=stop): …", False),
    ("AI 返回空内容(finish_reason=stop, completion_tokens=0)", False),
    ("timeout", False),
])
def test_sync_failure_predicate_is_narrow(msg, expect):
    assert ai_provider._is_thinking_budget_failure_sync(_Boom(msg)) is expect


def _patch_common(monkeypatch):
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)
    monkeypatch.setattr(ai_provider, "is_codex_cli_provider", lambda: False)
    monkeypatch.setattr(ai_provider, "current_api_style",
                        lambda: ai_provider.API_STYLE_CHAT)


@pytest.mark.asyncio
async def test_stream_retries_without_thinking_and_tells_the_user(monkeypatch, caplog):
    calls: list[bool] = []

    async def fake_stream(_msgs, *, temperature, max_tokens, timeout, thinking_off=False, **_k):
        calls.append(thinking_off)
        if not thinking_off:
            raise RuntimeError(
                "AI 只返回了思考内容、没有正文(4502 个 chunk, finish_reason=['length'])")
        for t in ("降级后的", "分析正文"):
            yield t

    _patch_common(monkeypatch)
    monkeypatch.setattr(ai_provider, "_stream_openai", fake_stream)

    with caplog.at_level(logging.WARNING, logger="app.services.ai_provider"):
        out = [c async for c in ai_provider.stream_ai_text([{"role": "user", "content": "x"}])]

    assert calls == [False, True], f"应先正常试一次再关思考重试一次, 实际 {calls}"
    assert out[0] == ai_provider._THINKING_FALLBACK_NOTICE, "没有向用户说明这是降级产出"
    assert "".join(out[1:]) == "降级后的分析正文"
    assert any("降级" in r.getMessage() for r in caplog.records), "降级没有留下日志痕迹"


@pytest.mark.asyncio
async def test_stream_does_not_retry_after_yielding(monkeypatch):
    """已经吐过字再抛错 ⇒ **不重试**, 否则用户会看到重复内容。"""
    calls: list[bool] = []

    async def fake_stream(_msgs, *, temperature, max_tokens, timeout, thinking_off=False, **_k):
        calls.append(thinking_off)
        yield "前半段"
        raise RuntimeError(
            "AI 只返回了思考内容、没有正文(4502 个 chunk, finish_reason=['length'])")

    _patch_common(monkeypatch)
    monkeypatch.setattr(ai_provider, "_stream_openai", fake_stream)

    got = []
    with pytest.raises(RuntimeError):
        async for c in ai_provider.stream_ai_text([{"role": "user", "content": "x"}]):
            got.append(c)
    assert calls == [False], "吐过字之后还重试了, 用户会看到重复内容"
    assert got == ["前半段"]


@pytest.mark.asyncio
async def test_stream_other_errors_not_retried(monkeypatch):
    calls: list[bool] = []

    async def fake_stream(_msgs, *, temperature, max_tokens, timeout, thinking_off=False, **_k):
        calls.append(thinking_off)
        raise RuntimeError("401 Unauthorized")
        yield ""            # pragma: no cover - 使其成为异步生成器

    _patch_common(monkeypatch)
    monkeypatch.setattr(ai_provider, "_stream_openai", fake_stream)

    with pytest.raises(RuntimeError, match="401"):
        async for _ in ai_provider.stream_ai_text([{"role": "user", "content": "x"}]):
            pass
    assert calls == [False], "鉴权失败也去重试, 只会让用户白等一轮"


@pytest.mark.asyncio
async def test_generate_retries_and_marks_audit_function(monkeypatch, caplog):
    seen: list[dict] = []

    async def fake_once(_msgs, *, temperature, max_tokens, timeout,
                        purpose="", function="", data_dir=None, thinking_off=False):
        seen.append({"function": function, "thinking_off": thinking_off})
        if not thinking_off:
            raise RuntimeError("AI 只返回了思考内容、没有正文(finish_reason=length): …")
        return '{"items": []}'

    monkeypatch.setattr(ai_provider, "is_codex_cli_provider", lambda: False)
    monkeypatch.setattr(ai_provider, "_run_openai_once", fake_once)

    with caplog.at_level(logging.WARNING, logger="app.services.ai_provider"):
        out = await ai_provider.generate_ai_text(
            [{"role": "user", "content": "x"}], function="新闻AI分析")

    assert out == '{"items": []}', "降级说明**不许**混进正文 —— 调用方要拿去解析 JSON"
    assert [s["thinking_off"] for s in seen] == [False, True]
    assert seen[1]["function"] == "新闻AI分析(降级重试)", (
        f"审计里没标出这次是降级产出的: {seen[1]['function']}")
    assert any("降级" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_generate_other_errors_not_retried(monkeypatch):
    calls: list[bool] = []

    async def fake_once(_msgs, *, temperature, max_tokens, timeout,
                        purpose="", function="", data_dir=None, thinking_off=False):
        calls.append(thinking_off)
        raise RuntimeError("AI 返回空内容(finish_reason=stop, completion_tokens=0)")

    monkeypatch.setattr(ai_provider, "is_codex_cli_provider", lambda: False)
    monkeypatch.setattr(ai_provider, "_run_openai_once", fake_once)

    with pytest.raises(RuntimeError):
        await ai_provider.generate_ai_text([{"role": "user", "content": "x"}])
    assert calls == [False]


def test_retry_budget_has_no_headroom(monkeypatch):
    monkeypatch.setattr(ai_provider, "current_api_style",
                        lambda: ai_provider.API_STYLE_CHAT)
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.wire_max_tokens(4500, thinking_off=True) == 4500
    assert ai_provider.thinking_request_kwargs(thinking_off=True) == {
        "extra_body": {"thinking": {"type": "disabled"}}}


@pytest.mark.asyncio
async def test_cache_hit_carries_degraded_provenance(monkeypatch, tmp_path):
    """A2 的降级结果照样会进缓存。若命中时只报"(缓存命中)", 降级来源就丢了 ——
    那比原始那次更隐蔽(原始那次日志里至少有 warning, 命中连 warning 都没有)。
    """
    from app.services import ai_cache
    recorded: list[str] = []

    msgs = [{"role": "user", "content": "x"}]
    ai_cache.put(str(tmp_path), "m", msgs, "降级产出的内容",
                 function="新闻AI分析(降级重试)")

    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")

    import app.services.ai_audit as _aud
    monkeypatch.setattr(_aud, "record",
                        lambda *a, **k: recorded.append(k.get("function", "")))

    out = await ai_provider._run_openai_once(
        msgs, temperature=0.2, max_tokens=100, timeout=5,
        function="新闻AI分析", data_dir=str(tmp_path))

    assert out == "降级产出的内容"
    assert recorded and "降级" in recorded[0], (
        f"缓存命中没有透传降级来源, 成了无痕的静默降级: {recorded}")


@pytest.mark.asyncio
async def test_cache_hit_normal_content_not_mislabeled(monkeypatch, tmp_path):
    """正常内容的命中**不许**被标成降级 —— 误标同样是撒谎。"""
    from app.services import ai_cache
    recorded: list[str] = []

    msgs = [{"role": "user", "content": "y"}]
    ai_cache.put(str(tmp_path), "m", msgs, "正常内容", function="新闻AI分析")

    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")

    import app.services.ai_audit as _aud
    monkeypatch.setattr(_aud, "record",
                        lambda *a, **k: recorded.append(k.get("function", "")))

    out = await ai_provider._run_openai_once(
        msgs, temperature=0.2, max_tokens=100, timeout=5,
        function="新闻AI分析", data_dir=str(tmp_path))

    assert out == "正常内容"
    assert recorded and "降级" not in recorded[0], f"正常内容被误标成降级: {recorded}"
