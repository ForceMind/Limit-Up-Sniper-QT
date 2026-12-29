from __future__ import annotations

import ast
import asyncio
import pathlib
from types import SimpleNamespace

import pytest

from app.services import ai_provider

SRC = pathlib.Path(__file__).resolve().parents[1] / "app" / "services" / "ai_provider.py"


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)
        self.finish_reason = "stop"


class _Usage:
    prompt_tokens = 10
    completion_tokens = 10


class _Resp:
    def __init__(self, content="正文"):
        self.choices = [_Choice(content)]
        self.usage = _Usage()


class _ChatProbeClient:
    """非流式 create() 直接返回 _Resp; 流式 create(stream=True) 返回一个
    延迟后吐一个 delta 块的异步生成器。两条路径共用同一份"同时在飞"计数。"""

    def __init__(self, state, hold=0.05):
        self.chat = self
        self.completions = self
        self._state = state
        self._hold = hold

    async def create(self, stream=False, **_kw):
        st = self._state
        st["in_flight"] += 1
        st["max_in_flight"] = max(st["max_in_flight"], st["in_flight"])
        if not stream:
            await asyncio.sleep(self._hold)
            st["in_flight"] -= 1
            return _Resp()

        async def _gen():
            await asyncio.sleep(self._hold)
            st["in_flight"] -= 1
            choice = SimpleNamespace(
                delta=SimpleNamespace(content="正文", reasoning_content=None),
                finish_reason="stop")
            yield SimpleNamespace(usage=None, choices=[choice])
        return _gen()

    async def close(self):
        pass


class _RespEvent:
    def __init__(self, etype, delta=""):
        self.type = etype
        self.delta = delta


class _ResponsesProbeClient:
    """`responses.create()` 版本, 同样先记并发再吐一个 delta 事件。"""

    def __init__(self, state, hold=0.05):
        self.responses = self
        self._state = state
        self._hold = hold

    async def create(self, **_kw):
        st = self._state
        st["in_flight"] += 1
        st["max_in_flight"] = max(st["max_in_flight"], st["in_flight"])

        async def _gen():
            await asyncio.sleep(self._hold)
            st["in_flight"] -= 1
            yield _RespEvent("response.output_text.delta", "正文")
        return _gen()

    async def close(self):
        pass


def _patch_chat(monkeypatch, state, hold=0.05):
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda *_a, **_kw: _ChatProbeClient(state, hold))
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "deepseek-v4-flash")
    monkeypatch.setattr(ai_provider, "current_api_style", lambda: "chat")


@pytest.mark.asyncio
async def test_non_stream_calls_are_capped_and_queue_not_reject(monkeypatch):
    """① + ②: 容量设成 2, 并发发起 5 个非流式调用 —— 同时在飞的必须 <=2,
    但 5 个最终都要成功返回(排队, 不是拒绝/报错)。"""
    monkeypatch.setattr(ai_provider, "_ai_concurrency_sem", asyncio.Semaphore(2))
    state = {"in_flight": 0, "max_in_flight": 0}
    _patch_chat(monkeypatch, state)

    async def _one():
        return await ai_provider._run_openai_once(
            [{"role": "user", "content": "x"}], temperature=0.5, max_tokens=100, timeout=30)

    results = await asyncio.gather(*[_one() for _ in range(5)])
    assert len(results) == 5 and all(r == "正文" for r in results), \
        "超出容量的请求应该排队后仍然成功, 不能报错或被丢弃"
    assert state["max_in_flight"] == 2, (
        "回归校验失败，请检查上方断言")


@pytest.mark.asyncio
async def test_stream_and_non_stream_share_one_budget(monkeypatch):
    """③: 容量设成 1, 一个非流式调用与一个流式调用并发发起 —— 两者必须互相
    看得见对方占用(串行, 不能同时在飞), 证明它们共用同一个信号量而不是
    各自独立各开一份。"""
    monkeypatch.setattr(ai_provider, "_ai_concurrency_sem", asyncio.Semaphore(1))
    state = {"in_flight": 0, "max_in_flight": 0}
    _patch_chat(monkeypatch, state, hold=0.08)

    async def _consume_stream():
        chunks = []
        async for delta in ai_provider._stream_openai(
                [{"role": "user", "content": "x"}], temperature=0.5, max_tokens=100, timeout=30):
            chunks.append(delta)
        return "".join(chunks)

    async def _non_stream():
        return await ai_provider._run_openai_once(
            [{"role": "user", "content": "x"}], temperature=0.5, max_tokens=100, timeout=30)

    r_stream, r_plain = await asyncio.gather(_consume_stream(), _non_stream())
    assert r_stream == "正文" and r_plain == "正文"
    assert state["max_in_flight"] == 1, (
        "回归校验失败，请检查上方断言")


@pytest.mark.asyncio
async def test_stream_responses_does_not_double_acquire_when_nested(monkeypatch):
    '④: responses 口径下 `_run_openai_once` 内部会把已建好的 client 传给'
    monkeypatch.setattr(ai_provider, "_ai_concurrency_sem", asyncio.Semaphore(1))
    state = {"in_flight": 0, "max_in_flight": 0}
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda *_a, **_kw: _ResponsesProbeClient(state, hold=0.02))
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "deepseek-v4-flash")
    monkeypatch.setattr(ai_provider, "current_api_style", lambda: "responses")

    try:
        content = await asyncio.wait_for(
            ai_provider._run_openai_once(
                [{"role": "user", "content": "x"}], temperature=0.5, max_tokens=100, timeout=30),
            timeout=2.0)
    except TimeoutError:
        pytest.fail("卡死超过2秒 —— _stream_responses 被 _run_openai_once 内部调用时"
                    "重复占用了并发闸, 容量=1 时自我死锁")
    assert content == "正文"


def test_all_three_outbound_call_sites_hold_the_concurrency_gate():
    '结构棘轮: 三个出口(`_run_openai_once`/`_stream_openai`/`_stream_responses`)'
    src = SRC.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for name in ("_run_openai_once", "_stream_openai", "_stream_responses"):
        fn = next(f for f in ast.walk(tree)
                  if isinstance(f, ast.AsyncFunctionDef) and f.name == name)
        assert "_ai_concurrency_sem" in ast.dump(fn), f"{name} 没有接入账号级并发闸"
