from __future__ import annotations

import types
from pathlib import Path

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services import ai_provider, news_ai, news_sync

_KEY = "test-remote-key"


def _write_news(data_dir, ids: list[str]):
    nd = Path(data_dir) / "news"
    nd.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "id": ids, "title": [f"标题{i}" for i in ids],
        "content": [f"正文{i}" for i in ids],
        "time": ["2026-08-27 10:00:00"] * len(ids),
    }).write_parquet(nd / "news.parquet")


def _fake_batch_factory(seen: list):
    async def _batch(items):
        seen.append([str(r.get("id")) for r in items])
        return [{"news_id": str(r["id"]), "title": str(r.get("title", "")),
                 "codes": [], "names": [], "concept": "", "sentiment": "中性",
                 "time_scope": "短期", "category": "其他", "score": 1.0,
                 "reason": "测试"} for r in items]
    return _batch


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _task(env, task, **params):
    return env.client.post("/api/remote/task", json={"task": task, **params},
                           headers={"X-API-Key": _KEY})


def test_analyze_pending_analyzes_unanalyzed_news(env, monkeypatch):
    _write_news(env.dd, ["n1", "n2", "n3"])
    seen: list = []
    monkeypatch.setattr(news_ai, "analyze_news_batch", _fake_batch_factory(seen))
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)

    r = _task(env, "news_analyze_pending")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["analyzed"] == 3 and body["pending"] == 0
    assert sorted(x for b in seen for x in b) == ["n1", "n2", "n3"]


def test_analyze_pending_does_not_resend_already_analyzed(env, monkeypatch):
    '核心回归: 已经分析过的新闻(哪怕结果只在delta里)不许被第二次送进AI'
    _write_news(env.dd, ["n1", "n2"])
    seen: list = []
    monkeypatch.setattr(news_ai, "analyze_news_batch", _fake_batch_factory(seen))
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)

    r1 = _task(env, "news_analyze_pending")
    assert r1.json()["analyzed"] == 2
    seen.clear()

    r2 = _task(env, "news_analyze_pending")
    assert r2.json() == {"task": "news_analyze_pending", "status": "ok",
                         "analyzed": 0, "pending": 0}
    assert seen == [], "已分析过的新闻不该被第二次送进AI"


def test_analyze_pending_respects_limit(env, monkeypatch):
    _write_news(env.dd, [f"n{i}" for i in range(10)])
    seen: list = []
    monkeypatch.setattr(news_ai, "analyze_news_batch", _fake_batch_factory(seen))
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)

    r = _task(env, "news_analyze_pending", limit=4)
    body = r.json()
    assert body["analyzed"] == 4 and body["pending"] == 6


def test_analyze_pending_without_ai_configured_is_honest_error(env, monkeypatch):
    _write_news(env.dd, ["n1"])
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: False)

    r = _task(env, "news_analyze_pending")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "error" and "AI" in body["reason"]


def test_analyze_pending_no_news_is_safe_noop(env, monkeypatch):
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)
    r = _task(env, "news_analyze_pending")
    assert r.json() == {"task": "news_analyze_pending", "status": "ok",
                        "analyzed": 0, "pending": 0}


def test_news_sync_fetches_and_analyzes_when_ai_configured(env, monkeypatch):
    fetched = pl.DataFrame({
        "id": ["f1", "f2"], "title": ["新1", "新2"], "content": ["c1", "c2"],
        "time": ["2026-08-27 09:00:00"] * 2,
    })
    monkeypatch.setattr(news_sync, "fetch_all_sources", lambda pages=2: fetched)
    seen: list = []
    monkeypatch.setattr(news_ai, "analyze_news_batch", _fake_batch_factory(seen))
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)

    r = _task(env, "news_sync")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["ai_enabled"] is True
    assert body["total_news"] == 2 and body["analyzed"] == 2
    assert sorted(x for b in seen for x in b) == ["f1", "f2"]


def test_news_sync_skips_analysis_when_ai_not_configured(env, monkeypatch):
    fetched = pl.DataFrame({
        "id": ["f1"], "title": ["新1"], "content": ["c1"],
        "time": ["2026-08-27 09:00:00"],
    })
    monkeypatch.setattr(news_sync, "fetch_all_sources", lambda pages=2: fetched)
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: False)

    r = _task(env, "news_sync")
    body = r.json()
    assert body["status"] == "ok" and body["ai_enabled"] is False
    assert body["analyzed"] == 0 and body["total_news"] == 1


def test_news_sync_no_new_articles_is_safe(env, monkeypatch):
    monkeypatch.setattr(news_sync, "fetch_all_sources", lambda pages=2: pl.DataFrame())
    monkeypatch.setattr(ai_provider, "ai_configured", lambda: True)

    r = _task(env, "news_sync")
    body = r.json()
    assert body["status"] == "ok" and body["total_news"] == 0 and body["analyzed"] == 0
