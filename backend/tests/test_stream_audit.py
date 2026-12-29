from __future__ import annotations

import ast
import inspect
import json
import pathlib
import types

import pytest

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


class _FakeDelta:
    def __init__(self, content=None):
        self.content = content
        self.reasoning_content = None


class _FakeChoice:
    def __init__(self, content=None, finish_reason=None):
        self.delta = _FakeDelta(content)
        self.finish_reason = finish_reason


class _FakeChunk:
    def __init__(self, content=None, usage=None, finish_reason=None):
        self.choices = [_FakeChoice(content, finish_reason)] if content is not None else []
        self.usage = usage


class _FakeUsage:
    def __init__(self, pt, ct, cached=0):
        self.prompt_tokens = pt
        self.completion_tokens = ct
        self.prompt_tokens_details = types.SimpleNamespace(cached_tokens=cached)


def _fake_client(chunks, captured: dict):
    class _Completions:
        async def create(self, **kw):
            captured.update(kw)

            async def _gen():
                for c in chunks:
                    yield c
            return _gen()

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

        async def close(self):
            pass
    return _Client()


async def _drain(gen):
    out = []
    async for x in gen:
        out.append(x)
    return "".join(out)


def _read_audit(dd) -> list[dict]:
    d = pathlib.Path(dd) / "ai_audit"
    rows = []
    for f in d.glob("*.jsonl"):
        rows += [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln]
    return rows


@pytest.mark.asyncio
async def test_stream_writes_audit_with_usage(tmp_path, monkeypatch):
    """① 正常流式: 落一条审计, token 来自上游 usage chunk。"""
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    cap: dict = {}
    chunks = [_FakeChunk("你好"), _FakeChunk("世界"),
              _FakeChunk(usage=_FakeUsage(1200, 800, cached=900))]
    monkeypatch.setattr(ai_provider, "_openai_client", lambda *a, **k: _fake_client(chunks, cap))

    text = await _drain(ai_provider._stream_openai(
        [{"role": "user", "content": "hi"}], temperature=0.5, max_tokens=100,
        timeout=5, purpose="diagnose", function="个股诊断", data_dir=str(tmp_path)))

    assert text == "你好世界"
    rows = _read_audit(tmp_path)
    assert len(rows) == 1, f"流式必须落审计, 实际 {rows}"
    r = rows[0]
    assert r["purpose"] == "diagnose" and r["function"] == "个股诊断"
    assert r["prompt_tokens"] == 1200 and r["completion_tokens"] == 800
    assert r["cache_hit_tokens"] == 900
    assert r["cost_cny"] > 0


@pytest.mark.asyncio
async def test_stream_without_usage_records_zero_and_flags_it(tmp_path, monkeypatch):
    """② 网关不回 usage: 记 0 但**标注出来**, 绝不估算 —— 估算出来的花费是编的,
    与供应商账单对账时会把人带沟里。"""
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    cap: dict = {}
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda *a, **k: _fake_client([_FakeChunk("答")], cap))

    await _drain(ai_provider._stream_openai(
        [{"role": "user", "content": "hi"}], temperature=0.5, max_tokens=100,
        timeout=5, purpose="review", function="市场复盘", data_dir=str(tmp_path)))

    r = _read_audit(tmp_path)[0]
    assert r["prompt_tokens"] == 0 and r["completion_tokens"] == 0
    assert "usage缺失" in r["function"], "拿不到用量必须留痕, 否则账本静默偏低"
    assert r["ok"] is True


@pytest.mark.asyncio
async def test_stream_failure_is_audited_too(tmp_path, monkeypatch):
    """失败的调用也花钱(已消耗的 token 照样计费), 也必须进账本。"""
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    cap: dict = {}
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda *a, **k: _fake_client([_FakeChunk(usage=_FakeUsage(500, 0))], cap))

    with pytest.raises(RuntimeError):
        await _drain(ai_provider._stream_openai(
            [{"role": "user", "content": "hi"}], temperature=0.5, max_tokens=100,
            timeout=5, purpose="diagnose", function="个股诊断", data_dir=str(tmp_path)))

    rows = _read_audit(tmp_path)
    assert len(rows) == 1 and rows[0]["ok"] is False
    assert rows[0]["prompt_tokens"] == 500


@pytest.mark.asyncio
async def test_request_asks_for_usage(tmp_path, monkeypatch):
    """③ 不带 include_usage 的话上游根本不回传用量 —— 审计代码写得再对也拿不到数。"""
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_key", lambda: "k")
    cap: dict = {}
    monkeypatch.setattr(ai_provider, "_openai_client",
                        lambda *a, **k: _fake_client([_FakeChunk("x")], cap))
    await _drain(ai_provider._stream_openai(
        [{"role": "user", "content": "hi"}], temperature=0.5, max_tokens=100,
        timeout=5, data_dir=str(tmp_path)))
    assert cap.get("stream_options", {}).get("include_usage") is True


def test_ratchet_stream_path_has_audit_call():
    """源码级: _stream_openai 里必须有 ai_audit.record —— 防有人把 finally 里那段删掉。"""
    from app.services import ai_provider
    src = inspect.getsource(ai_provider._stream_openai)
    tree = ast.parse(src.strip())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert any(getattr(c.func, "attr", "") == "record" for c in calls), (
        "流式路径没有写审计 —— 这部分花费会对账本和日额度闸同时隐形")
