'AI 客户端必须被关闭, 且**只关自己建的那个**'
from __future__ import annotations

import pytest

from app.services import ai_provider


class FakeClient:
    """够用的假客户端: 记录关闭次数, 并能按需在调用时抛错。"""

    def __init__(self, *, fail: bool = False):
        self.closed = 0
        self.fail = fail
        self.responses = self
        self.chat = self
        self.completions = self

    async def close(self):
        self.closed += 1

    async def create(self, **_kw):
        if self.fail:
            raise RuntimeError("上游炸了")
        return _OneChunkStream()


class _OneChunkStream:
    '产出**一个**内容块的假流'

    def __init__(self):
        self._events = [
            _Delta("response.output_text.delta", "ok"),
        ]

    def __aiter__(self):
        async def _gen():
            for e in self._events:
                yield e
        return _gen()


class _Delta:
    """同时满足两种口径的读取方式: responses 读 .type/.delta, chat 读 .choices[0].delta.content。"""

    def __init__(self, etype: str, text: str):
        self.type = etype
        self.delta = text
        self.choices = [_ChatChoice(text)]


class _ChatChoice:
    def __init__(self, text: str):
        self.delta = _ChatDelta(text)


class _ChatDelta:
    def __init__(self, text: str):
        self.content = text


@pytest.fixture()
def patched(monkeypatch):
    made: list[FakeClient] = []

    def _factory(_key, _timeout, fail=False):
        c = FakeClient(fail=fail)
        made.append(c)
        return c

    monkeypatch.setattr(ai_provider, "_openai_client", lambda k, t: _factory(k, t))
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    return made


@pytest.mark.asyncio
async def test_stream_responses_closes_client_it_created(patched):
    """自己建的 client: 流跑完必须关。"""
    async for _ in ai_provider._stream_responses(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=10, timeout=5):
        pass
    assert len(patched) == 1
    assert patched[0].closed == 1


@pytest.mark.asyncio
async def test_stream_responses_does_not_close_caller_client(patched):
    """⚠️调用方传进来的 client **不能关** —— 那是别人的连接池, 关了会打断调用方。"""
    caller = FakeClient()
    async for _ in ai_provider._stream_responses(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=10, timeout=5, client=caller):
        pass
    assert caller.closed == 0, "传入的 client 被关掉了"
    assert len(patched) == 0, "传了 client 还另建了一个"


@pytest.mark.asyncio
async def test_stream_openai_closes_on_exception(monkeypatch):
    """上游抛错也要关 —— finally 而不是"跑完再关"。"""
    made: list[FakeClient] = []

    def _factory(_k, _t):
        c = FakeClient(fail=True)
        made.append(c)
        return c

    monkeypatch.setattr(ai_provider, "_openai_client", _factory)
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    with pytest.raises(RuntimeError):
        async for _ in ai_provider._stream_openai(
                [{"role": "user", "content": "x"}],
                temperature=0.2, max_tokens=10, timeout=5):
            pass
    assert made and made[0].closed == 1


@pytest.mark.asyncio
async def test_stream_openai_closes_on_early_break(monkeypatch):
    '消费方提前 break: 生成器被 aclose 时 finally 仍要跑到'
    made: list[FakeClient] = []

    class TwoChunks:
        def __aiter__(self):
            async def _gen():
                for text in ("第一块", "第二块", "第三块"):
                    yield _Delta("response.output_text.delta", text)
            return _gen()

    class C(FakeClient):
        async def create(self, **_kw):
            return TwoChunks()

    def _factory(_k, _t):
        c = C()
        made.append(c)
        return c

    monkeypatch.setattr(ai_provider, "_openai_client", _factory)
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "m")
    gen = ai_provider._stream_openai([{"role": "user", "content": "x"}],
                                     temperature=0.2, max_tokens=10, timeout=5)
    async for _ in gen:
        break
    await gen.aclose()
    assert made and made[0].closed == 1


def test_no_unclosed_client_call_sites():

    import inspect
    src = inspect.getsource(ai_provider)
    calls = src.count("_openai_client(ai_key, timeout)")
    closes = src.count("await client.close()")
    assert calls >= 3, f"调用点少于已知的 3 处({calls}) —— 是被删了还是改了写法?"
    assert calls == closes, (
        f"{calls} 个 _openai_client 调用点但只有 {closes} 处 await client.close() —— "
        "新增调用点必须自带 finally 关闭(连接池不关会泄漏, 见本文件头的事故记录)")
