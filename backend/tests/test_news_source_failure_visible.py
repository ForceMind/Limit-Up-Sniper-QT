from __future__ import annotations

import json
import logging

import pytest

from app.services import news_sync


@pytest.fixture
def sources(monkeypatch):
    """东财/新浪正常, 财联社可控。返回 (设置财联社行为的函数, 调用记录)。"""
    import polars as pl

    monkeypatch.setattr(news_sync, "fetch_recent_news",
                        lambda pages=2: pl.DataFrame([{"id": "em_1", "time": "", "title": "东财",
                                                       "content": "", "source": "eastmoney"}]))
    monkeypatch.setattr(news_sync, "_fetch_sina",
                        lambda: [{"id": "sina_1", "time": "", "title": "新浪",
                                  "content": "", "source": "sina"}])
    return monkeypatch


def test_cls_failure_does_not_kill_other_sources(sources, caplog):
    """财联社挂了, 东财/新浪的新闻仍须照常返回 —— 不能一起丢。"""
    def _boom():
        raise news_sync.NewsSourceError("cls", "HTTP Error 404: Not Found")
    sources.setattr(news_sync, "_fetch_cls", _boom)

    with caplog.at_level(logging.ERROR):
        df = news_sync.fetch_all_sources(pages=1)

    assert not df.is_empty()
    assert set(df["source"].to_list()) == {"eastmoney", "sina"}


def test_cls_failure_logs_at_error_level(sources, caplog):
    """必须是 ERROR —— 原来是 INFO, 淹在日志里没人看见。"""
    def _boom():
        raise news_sync.NewsSourceError("cls", "HTTP Error 404: Not Found")
    sources.setattr(news_sync, "_fetch_cls", _boom)

    with caplog.at_level(logging.INFO):
        news_sync.fetch_all_sources(pages=1)

    errs = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errs, "新闻源失败没有 ERROR 级日志 = 又被静默了"
    assert any("财联社" in r.getMessage() or "cls" in r.getMessage() for r in errs)


def test_cls_failure_writes_visible_alert(sources, tmp_path):
    """写告警落盘, 界面「监控中心」能看到 —— 光有日志用户还是不知道。"""
    def _boom():
        raise news_sync.NewsSourceError("cls", "HTTP Error 404: Not Found")
    sources.setattr(news_sync, "_fetch_cls", _boom)
    sources.setattr(news_sync, "_resolve_alert_dir", lambda: tmp_path)

    news_sync.fetch_all_sources(pages=1)

    p = tmp_path / "user_data" / "alerts.jsonl"
    assert p.exists(), "失败没有写告警"
    events = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert any(e.get("source") == "news_sync" and "cls" in json.dumps(e, ensure_ascii=False)
               for e in events)


def test_all_sources_ok_writes_no_alert(sources, tmp_path):
    """全都正常时不许乱报警 —— 否则告警会被噪音淹没。"""
    sources.setattr(news_sync, "_fetch_cls",
                    lambda: [{"id": "cls_1", "time": "", "title": "财联社",
                              "content": "", "source": "cls"}])
    sources.setattr(news_sync, "_resolve_alert_dir", lambda: tmp_path)

    df = news_sync.fetch_all_sources(pages=1)

    assert len(df) == 3
    assert not (tmp_path / "user_data" / "alerts.jsonl").exists()


def test_cls_signature_matches_site_algorithm():
    """签名 = 参数排序拼串 → SHA1 → MD5。用真实抓包样本反算校验。"""
    got = news_sync._cls_sign({
        "app": "CailianpressWeb", "lastTime": "1785331486",
        "name": "refreshTenTelegraph", "os": "web", "sv": "8.7.9",
    })
    assert got == "46c544b26ee7acbe44db09c9900187f8"


def test_sync_news_accepts_injected_rows_without_touching_global():
    'sync_news 支持直接喂数据, 测试不必再改模块全局'
    import inspect
    sig = inspect.signature(news_sync.sync_news)
    assert "rows" in sig.parameters, "sync_news 缺少注入口子, 测试只能改全局 → 会泄漏"
    assert sig.parameters["rows"].default is None
