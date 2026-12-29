from __future__ import annotations

import asyncio
import logging

import pytest

from app.services import ai_provider, news_ai


def test_stream_ai_text_raises_when_unconfigured(monkeypatch):
    monkeypatch.setattr(ai_provider, "ai_configured", lambda *a, **k: False)

    async def _run():
        async for _ in ai_provider.stream_ai_text([{"role": "user", "content": "hi"}]):
            pytest.fail("未配置时不该产出任何内容")

    with pytest.raises(RuntimeError, match="API Key 未配置"):
        asyncio.run(_run())


def test_stream_and_nonstream_agree_on_unconfigured(monkeypatch):
    """两条路径对"未配置"的反应必须一致 —— 一条 raise 一条静默正是这次的 bug。"""
    monkeypatch.setattr(ai_provider, "ai_configured", lambda *a, **k: False)
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "")

    async def _stream():
        async for _ in ai_provider.stream_ai_text([{"role": "user", "content": "hi"}]):
            pass

    async def _nonstream():
        return await ai_provider._run_openai_once(
            [{"role": "user", "content": "hi"}],
            temperature=0.3, max_tokens=10, timeout=5)

    for coro in (_stream(), _nonstream()):
        with pytest.raises(RuntimeError, match="API Key 未配置"):
            asyncio.run(coro)


def test_news_batch_logs_a_warning_when_unconfigured(monkeypatch, caplog):
    monkeypatch.setattr(news_ai, "ai_configured", lambda *a, **k: False)
    monkeypatch.setattr(news_ai, "current_ai_provider", lambda: "openai")

    with caplog.at_level(logging.WARNING):
        out = asyncio.run(news_ai.analyze_news_batch(
            [{"id": 1, "title": "测试", "content": "x"}]))

    assert out == []
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "AI 未配置" in msgs, f"未配置时没有留下任何日志痕迹: {msgs!r}"
    assert "未被分析" in msgs, "日志没说清这批新闻的实际下场"


def test_news_batch_stays_quiet_when_there_is_simply_no_news(monkeypatch, caplog):
    """反向: "确实没有新闻要分析"是正常状态, 不该刷 warning(否则告警疲劳)。"""
    monkeypatch.setattr(news_ai, "ai_configured", lambda *a, **k: False)
    with caplog.at_level(logging.WARNING):
        out = asyncio.run(news_ai.analyze_news_batch([]))
    assert out == []
    assert not [r for r in caplog.records if "AI 未配置" in r.getMessage()], (
        "空输入不该触发'AI 未配置'告警 —— 那两件事必须区分开")


def test_news_batch_checks_news_before_config(monkeypatch, caplog):
    """源码棘轮: `not news` 的判断必须在 `ai_configured()` **之前** ——
    顺序反了, 每次空轮询都会刷一条"AI 未配置"告警。"""
    import inspect
    src = inspect.getsource(news_ai.analyze_news_batch)
    assert src.index("if not news:") < src.index("if not ai_configured():"), (
        "空输入检查应在配置检查之前, 否则空轮询会刷告警")


class _FakeEvent:
    def __init__(self, etype, delta=""):
        self.type = etype
        self.delta = delta


class _FakeStream:
    def __init__(self, events):
        self._events = events

    def __aiter__(self):
        async def _gen():
            for e in self._events:
                yield e
        return _gen()


def _fake_client(monkeypatch, stream, *, responses=True):
    from unittest.mock import AsyncMock, MagicMock
    c = MagicMock()
    (c.responses if responses else c.chat.completions).create = AsyncMock(return_value=stream)
    c.close = AsyncMock()
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "sk-test")
    monkeypatch.setattr(ai_provider, "_openai_client", lambda *a, **k: c)
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "deepseek-chat")
    return c


def test_responses_style_with_no_text_events_raises_with_event_names(monkeypatch):
    """网关不支持 responses 口径时, 报错要**带上实际收到的事件名**指向配置问题。"""
    _fake_client(monkeypatch, _FakeStream([
        _FakeEvent("response.created"), _FakeEvent("response.completed")]))

    async def _run():
        async for _ in ai_provider._stream_responses(
                [{"role": "user", "content": "hi"}],
                temperature=0.5, max_tokens=100, timeout=10):
            pass

    with pytest.raises(RuntimeError) as ei:
        asyncio.run(_run())
    msg = str(ei.value)
    assert "response.created" in msg, "没带上实际事件名, 排查时看不出是口径问题"
    assert "chat" in msg, "没给出可操作的建议(改成 chat 口径)"


def test_responses_style_with_proper_deltas_works(monkeypatch):
    """反向: 事件名对得上时正常产出, 不许被上面的检查误伤。"""
    _fake_client(monkeypatch, _FakeStream([
        _FakeEvent("response.output_text.delta", "你"),
        _FakeEvent("response.output_text.delta", "好"),
        _FakeEvent("response.completed")]))

    async def _collect():
        return [c async for c in ai_provider._stream_responses(
            [{"role": "user", "content": "hi"}],
            temperature=0.5, max_tokens=100, timeout=10)]

    assert asyncio.run(_collect()) == ["你", "好"]


def test_chat_style_with_empty_stream_also_raises(monkeypatch):
    """chat 口径同样不许"正常结束但零产出" —— 那对调用方是"成功了但没内容"。"""
    class _ChatChunk:
        choices = []
    _fake_client(monkeypatch, _FakeStream([_ChatChunk()]), responses=False)

    async def _run():
        async for _ in ai_provider._stream_openai(
                [{"role": "user", "content": "hi"}],
                temperature=0.5, max_tokens=100, timeout=10):
            pass

    with pytest.raises(RuntimeError, match="未返回任何文本"):
        asyncio.run(_run())


class _ReasoningDelta:
    def __init__(self, reasoning="", content=""):
        self.reasoning_content = reasoning
        self.content = content


class _ReasoningChoice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _ReasoningChunk:
    def __init__(self, delta, finish_reason=None):
        self.choices = [_ReasoningChoice(delta, finish_reason)]


def test_stream_reasoning_only_reports_it_as_such(monkeypatch):
    """只吐思考不吐正文 ⇒ 报错要点明是这种情况, 并提示 max_tokens/换模型。"""
    _fake_client(monkeypatch, _FakeStream([
        _ReasoningChunk(_ReasoningDelta(reasoning="让我想想...")),
        _ReasoningChunk(_ReasoningDelta(reasoning="继续推理..."), finish_reason="length"),
    ]), responses=False)

    async def _run():
        async for _ in ai_provider._stream_openai(
                [{"role": "user", "content": "hi"}],
                temperature=0.5, max_tokens=100, timeout=10):
            pass

    with pytest.raises(RuntimeError) as ei:
        asyncio.run(_run())
    msg = str(ei.value)
    assert "只返回了思考内容" in msg, f"没识别出是推理模型只思考的情况: {msg}"
    assert "length" in msg, "没带上 finish_reason, 看不出是被 max_tokens 截断"
    assert "max_tokens" in msg, "没给出可操作方向"


def test_stream_reasoning_plus_content_works(monkeypatch):
    """反向: 既有思考又有正文时, 正常产出正文(不许被上面的检查误伤)。"""
    _fake_client(monkeypatch, _FakeStream([
        _ReasoningChunk(_ReasoningDelta(reasoning="思考中")),
        _ReasoningChunk(_ReasoningDelta(content="结论")),
        _ReasoningChunk(_ReasoningDelta(content="是这样")),
    ]), responses=False)

    async def _collect():
        return [c async for c in ai_provider._stream_openai(
            [{"role": "user", "content": "hi"}],
            temperature=0.5, max_tokens=100, timeout=10)]

    assert asyncio.run(_collect()) == ["结论", "是这样"], "正文被误拦了"


def test_empty_stream_error_carries_diagnostics(monkeypatch):
    """完全没内容(连 reasoning 都没有)时, 报错要带 chunk 数与 finish_reason ——
    排查时这两个数字能直接区分"根本没连上"与"连上了但被拒"。"""
    _fake_client(monkeypatch, _FakeStream([
        _ReasoningChunk(_ReasoningDelta(), finish_reason="content_filter"),
    ]), responses=False)

    async def _run():
        async for _ in ai_provider._stream_openai(
                [{"role": "user", "content": "hi"}],
                temperature=0.5, max_tokens=100, timeout=10):
            pass

    with pytest.raises(RuntimeError) as ei:
        asyncio.run(_run())
    msg = str(ei.value)
    assert "content_filter" in msg and "chunk" in msg, f"报错缺少可诊断信息: {msg}"
