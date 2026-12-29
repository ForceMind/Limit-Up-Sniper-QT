'思考吃光 max_tokens 导致正文为空时, 必须响亮失败并指出原因'
from __future__ import annotations

import pytest

from app.services import ai_provider


class _Msg:
    def __init__(self, content, reasoning=None):
        self.content = content
        if reasoning is not None:
            self.reasoning_content = reasoning


class _Choice:
    def __init__(self, content, reasoning=None, finish_reason="length"):
        self.message = _Msg(content, reasoning)
        self.finish_reason = finish_reason


class _Usage:
    prompt_tokens = 300
    completion_tokens = 2000


class _Resp:
    def __init__(self, content, reasoning=None, finish_reason="length"):
        self.choices = [_Choice(content, reasoning, finish_reason)]
        self.usage = _Usage()


def _patch_client(monkeypatch, resp):
    class _C:
        def __init__(self):
            self.chat = self
            self.completions = self
            self.closed = 0

        async def create(self, **_kw):
            return resp

        async def close(self):
            self.closed += 1

    made = []

    def _factory(_k, _t):
        c = _C()
        made.append(c)
        return c

    monkeypatch.setattr(ai_provider, "_openai_client", _factory)
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    monkeypatch.setattr(ai_provider, "current_ai_model", lambda: "deepseek-v4-flash")
    monkeypatch.setattr(ai_provider, "current_api_style", lambda: "chat")
    return made


@pytest.mark.asyncio
async def test_thinking_ate_budget_names_max_tokens(monkeypatch):
    """空正文 + 有思考 + length ⇒ 错误信息必须把矛头指向 max_tokens 被思考吃光。"""
    _patch_client(monkeypatch, _Resp("", reasoning="嗯……让我仔细想想" * 300))
    with pytest.raises(RuntimeError) as ei:
        await ai_provider._run_openai_once(
            [{"role": "user", "content": "x"}],
            temperature=0.5, max_tokens=2000, timeout=30)
    msg = str(ei.value)
    assert "length" in msg, f"没带上 finish_reason, 排查时只能靠猜: {msg}"
    assert "max_tokens" in msg, (
        "回归校验失败，请检查上方断言")


@pytest.mark.asyncio
async def test_empty_without_reasoning_points_elsewhere(monkeypatch):
    '没有思考内容的空响应, **不能**也甩锅给 max_tokens'
    _patch_client(monkeypatch, _Resp("", reasoning=None, finish_reason="stop"))
    with pytest.raises(RuntimeError) as ei:
        await ai_provider._run_openai_once(
            [{"role": "user", "content": "x"}],
            temperature=0.5, max_tokens=2000, timeout=30)
    msg = str(ei.value)
    assert "max_tokens" not in msg, f"无思考却怪到 max_tokens 头上, 会误导排查: {msg}"
    assert "stop" in msg


@pytest.mark.asyncio
async def test_normal_content_not_touched(monkeypatch):
    """有正文时一切照旧 —— 新增的检查不许误伤正常路径。"""
    _patch_client(monkeypatch, _Resp("这是正常的分析正文", reasoning="想了一下",
                                     finish_reason="stop"))
    out = await ai_provider._run_openai_once(
        [{"role": "user", "content": "x"}],
        temperature=0.5, max_tokens=2000, timeout=30)
    assert out == "这是正常的分析正文"


@pytest.mark.asyncio
async def test_truncated_but_has_content_is_returned(monkeypatch):
    """被 length 截断但**有正文**: 返回而不是抛错。

    半截正文对个股分析仍有价值(前端是流式逐字显示的, 用户已经看到了), 直接抛错反而
    把已产出的内容也丢掉。只有"零正文"才是彻底失败。
    """
    _patch_client(monkeypatch, _Resp("分析被截断了但有内容", reasoning="想了很久",
                                     finish_reason="length"))
    out = await ai_provider._run_openai_once(
        [{"role": "user", "content": "x"}],
        temperature=0.5, max_tokens=2000, timeout=30)
    assert out == "分析被截断了但有内容"
