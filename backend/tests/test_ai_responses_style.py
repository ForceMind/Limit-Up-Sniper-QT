from __future__ import annotations

import types

import pytest

from app.services import ai_provider


class _FakeDelta:
    """模拟 SDK 的 ResponseTextDeltaEvent。"""

    def __init__(self, delta: str):
        self.type = "response.output_text.delta"
        self.delta = delta


class _FakeNoise:
    """非文本事件(推理/完成等), 必须被忽略。"""

    def __init__(self, type_: str = "response.completed"):
        self.type = type_


class _FakeStream:
    def __init__(self, events):
        self._events = list(events)

    def __aiter__(self):
        async def _gen():
            for e in self._events:
                yield e
        return _gen()


class _FakeResponses:
    def __init__(self, events, calls):
        self._events = events
        self._calls = calls

    async def create(self, **kwargs):
        self._calls.append(kwargs)
        return _FakeStream(self._events)


class _FakeClient:
    def __init__(self, events, calls):
        self.responses = _FakeResponses(events, calls)


@pytest.fixture
def fake_responses(monkeypatch):
    """把 openai 客户端换成假的, 返回 (calls, 设置事件的函数)。"""
    calls: list[dict] = []
    events: list = [
        _FakeNoise("response.created"),
        _FakeDelta("涨"),
        _FakeNoise("response.reasoning_text.delta"),
        _FakeDelta("停"),
        _FakeNoise("response.completed"),
    ]
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda key, timeout: _FakeClient(events, calls))
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "sk-test")
    return calls


def _use_style(monkeypatch, style: str):
    monkeypatch.setattr(ai_provider, "current_ai_provider",
                        lambda: ai_provider.OPENAI_COMPAT_PROVIDER)
    monkeypatch.setattr(ai_provider, "current_api_style", lambda: style)
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "gpt-5.6-sol")


def test_api_style_defaults_to_chat(monkeypatch):
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d="": d)
    monkeypatch.setattr(ai_provider.settings, "ai_api_style", "")
    assert ai_provider.current_api_style() == ai_provider.API_STYLE_CHAT


def test_api_style_reads_config(monkeypatch):
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d="": "responses" if k == "ai_api_style" else d)
    assert ai_provider.current_api_style() == ai_provider.API_STYLE_RESPONSES


def test_api_style_unknown_value_falls_back_to_chat(monkeypatch):
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d="": "乱填的" if k == "ai_api_style" else d)
    assert ai_provider.current_api_style() == ai_provider.API_STYLE_CHAT


def test_responses_input_keeps_roles_and_content():
    msgs = [{"role": "system", "content": "你是分析师"},
            {"role": "user", "content": "今天大盘如何"}]
    assert ai_provider._responses_input(msgs) == [
        {"role": "system", "content": "你是分析师"},
        {"role": "user", "content": "今天大盘如何"},
    ]


@pytest.mark.asyncio
async def test_stream_uses_responses_endpoint_and_yields_text(monkeypatch, fake_responses):
    _use_style(monkeypatch, ai_provider.API_STYLE_RESPONSES)
    out = [c async for c in ai_provider.stream_ai_text(
        [{"role": "user", "content": "hi"}], max_tokens=100)]
    assert out == ["涨", "停"]
    assert len(fake_responses) == 1
    assert fake_responses[0]["stream"] is True
    assert fake_responses[0]["model"] == "gpt-5.6-sol"
    assert fake_responses[0]["max_output_tokens"] == 100


@pytest.mark.asyncio
async def test_generate_ai_text_collects_stream_when_responses_style(monkeypatch, fake_responses):
    _use_style(monkeypatch, ai_provider.API_STYLE_RESPONSES)
    monkeypatch.setattr(ai_provider, "_resolve_data_dir", lambda: None)
    got = await ai_provider.generate_ai_text([{"role": "user", "content": "hi"}], max_tokens=100)
    assert got == "涨停"
    assert fake_responses[0]["stream"] is True


@pytest.mark.asyncio
async def test_chat_style_does_not_touch_responses_endpoint(monkeypatch, fake_responses):
    """老式通道(DeepSeek 等)不能被这次改动带偏。"""
    _use_style(monkeypatch, ai_provider.API_STYLE_CHAT)
    monkeypatch.setattr(ai_provider, "_resolve_data_dir", lambda: None)

    called = {"chat": False}

    async def _create(**kwargs):
        called["chat"] = True
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="老式回复"))],
            usage=None)

    fake_chat_client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_create)))

    monkeypatch.setattr(ai_provider, "_openai_client", lambda key, timeout: fake_chat_client)
    got = await ai_provider.generate_ai_text([{"role": "user", "content": "hi"}])
    assert got == "老式回复"
    assert called["chat"] is True
    assert fake_responses == []
