from __future__ import annotations

import asyncio

import pytest

from app.services import ai_provider, news_ai


def _probe():
    """返回 (fake_chunk, 统计dict): 记录同时在飞数与分块顺序。"""
    stat = {"inflight": 0, "peak": 0, "order": []}

    async def _fake_chunk(chunk, *_a, **_k):
        stat["inflight"] += 1
        stat["peak"] = max(stat["peak"], stat["inflight"])
        stat["order"].append(int(chunk[0]["id"]))
        await asyncio.sleep(0.01)
        stat["inflight"] -= 1
        return [{"id": n["id"]} for n in chunk]

    return _fake_chunk, stat


def _news(n_chunks: int):
    return [{"id": i, "title": f"t{i}"} for i in range(news_ai._CHUNK * n_chunks)]


def test_sequential_defaults_to_off(monkeypatch):

    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config", lambda k, d=None: d)
    monkeypatch.setattr(ai_provider.settings, "ai_sequential", False)
    assert ai_provider.current_ai_sequential() is False


@pytest.mark.parametrize("stored,expected", [
    (True, True), ("true", True), ("1", True), ("是", True),
    (False, False), ("false", False), ("0", False), ("否", False),
    ("", False), ("乱填的", False),
])
def test_sequential_parses_stored_value(monkeypatch, stored, expected):
    monkeypatch.setattr(ai_provider.settings, "ai_sequential", False)
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d=None: stored if k == "ai_sequential" else d)
    assert ai_provider.current_ai_sequential() is expected


@pytest.mark.asyncio
async def test_sequential_on_runs_one_at_a_time(monkeypatch):
    fake, stat = _probe()
    monkeypatch.setattr(news_ai, "_analyze_chunk", fake)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    monkeypatch.setattr(news_ai, "current_ai_sequential", lambda: True)

    out = await news_ai.analyze_news_batch(_news(4))

    assert stat["peak"] == 1, f"开了串行还并发: 同时在飞 {stat['peak']} 个"
    assert stat["order"] == sorted(stat["order"])
    assert [o["id"] for o in out] == list(range(news_ai._CHUNK * 4))


@pytest.mark.asyncio
async def test_sequential_off_runs_concurrently(monkeypatch):
    fake, stat = _probe()
    monkeypatch.setattr(news_ai, "_analyze_chunk", fake)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    monkeypatch.setattr(news_ai, "current_ai_sequential", lambda: False)

    await news_ai.analyze_news_batch(_news(4))

    assert stat["peak"] > 1, "关了串行却还是一个一个发"


@pytest.mark.asyncio
async def test_sequential_off_keeps_result_order(monkeypatch):
    """并发下结果拼接顺序仍须与输入一致(gather 保序)。"""
    async def _fake_chunk(chunk, *_a, **_k):

        await asyncio.sleep(0.02 / (int(chunk[0]["id"]) + 1))
        return [{"id": n["id"]} for n in chunk]

    monkeypatch.setattr(news_ai, "_analyze_chunk", _fake_chunk)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    monkeypatch.setattr(news_ai, "current_ai_sequential", lambda: False)

    out = await news_ai.analyze_news_batch(_news(3))
    assert [o["id"] for o in out] == list(range(news_ai._CHUNK * 3))


def _style_only(monkeypatch, style: str, stored=None):
    """只给接口口径; ai_sequential 在 settings 与 secrets 里都视为未配置。"""
    cfg = {"ai_api_style": style}
    if stored is not None:
        cfg["ai_sequential"] = stored
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d=None: cfg.get(k, d))
    monkeypatch.setattr(ai_provider.settings, "ai_sequential", None, raising=False)


def test_unset_chat_style_defaults_concurrent(monkeypatch):

    _style_only(monkeypatch, "chat")
    assert ai_provider.current_ai_sequential() is False


def test_unset_responses_style_defaults_sequential(monkeypatch):

    _style_only(monkeypatch, "responses")
    assert ai_provider.current_ai_sequential() is True


@pytest.mark.parametrize("style", ["chat", "responses"])
@pytest.mark.parametrize("stored,expect", [
    (True, True), (False, False), ("true", True), ("off", False), ("否", False),
])
def test_explicit_value_overrides_style(monkeypatch, style, stored, expect):
    """设置页显式开/关必须压过口径推断 —— 两种口径下都要生效。"""
    _style_only(monkeypatch, style, stored)
    assert ai_provider.current_ai_sequential() is expect


@pytest.mark.parametrize("style,expect", [("chat", False), ("responses", True)])
@pytest.mark.parametrize("stored", ["", "乱填的"])
def test_empty_or_invalid_falls_back_to_style(monkeypatch, style, stored, expect):
    """空/非法值 = 未配置 → 回到口径推断(而非硬编码某一侧)。"""
    _style_only(monkeypatch, style, stored)
    assert ai_provider.current_ai_sequential() is expect


def test_env_explicit_value_still_wins_over_style(monkeypatch):
    """.env 里显式 ai_sequential=true 时, 即便是 chat 口径也应串行(手动覆盖)。"""
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda k, d=None: {"ai_api_style": "chat"}.get(k, d))
    monkeypatch.setattr(ai_provider.settings, "ai_sequential", True, raising=False)
    assert ai_provider.current_ai_sequential() is True
