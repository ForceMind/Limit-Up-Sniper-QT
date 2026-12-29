from __future__ import annotations

import inspect

import polars as pl

from app.api import news as news_api


def _fake_request(tmp_path):
    """仿 FastAPI Request: news.py 的 `_data_dir` 只取 request.app.state.repo.store.data_dir。"""
    from types import SimpleNamespace
    ns = SimpleNamespace
    return ns(app=ns(state=ns(repo=ns(store=ns(data_dir=str(tmp_path))))))


def test_routes_are_sync_not_async():
    """结构性断言: 这两个路由必须是同步函数, 才能被 FastAPI 自动扔进线程池。
    若又改回 `async def` 却不手工包 to_thread, 阻塞事件循环的老问题会原样复发。
    """
    assert not inspect.iscoroutinefunction(news_api.analyze_pending), \
        "analyze_pending 变回 async def 会让同步重活重新卡住事件循环"
    assert not inspect.iscoroutinefunction(news_api.sync), \
        "sync 变回 async def 会让同步重活重新卡住事件循环"


def test_analyze_pending_short_circuits_when_ai_not_configured(tmp_path, monkeypatch):
    """既有行为回归: 未配置 AI 时提前返回, 根本不提交任务/不碰 news_ai。"""
    from app.services import job_runner

    called = []
    monkeypatch.setattr(job_runner, "submit_or_run",
                        lambda *a, **kw: called.append(1))
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: False)

    req = _fake_request(tmp_path)
    result = news_api.analyze_pending(req, limit=60)
    assert result["status"] == "error"
    assert not called, "AI 未配置时不应该提交任务"


def test_sync_skips_ai_fetch_when_not_configured(tmp_path, monkeypatch):
    """既有行为回归: 未配置 AI 时不调用 fetch_all_sources 的二次拉取(all 角色,
    submit_or_run 当场执行 _run 闭包, 走到内部真实逻辑)。"""
    called = []
    monkeypatch.setattr("app.services.news_sync.sync_news", lambda dd: 0)
    monkeypatch.setattr(
        "app.services.news_sync.fetch_all_sources",
        lambda pages=2: called.append(1) or pl.DataFrame(),
    )
    monkeypatch.setattr("app.services.ai_provider.ai_configured", lambda: False)

    req = _fake_request(tmp_path)
    result = news_api.sync(req)
    assert result["analyzed"] == 0 and result["ai_enabled"] is False
    assert not called, "AI 未配置时不应触发二次拉取"
