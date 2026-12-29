'运维告警外发(飞书): 体检异常 / 调度任务失败 / 模型运行失败或跳过 / 日K不完整放弃'

from __future__ import annotations

import types
from datetime import date

import pytest

from app.services import ops_notify as on
from app.services import preferences, webhook_adapter

URL = "https://open.feishu.cn/open-apis/bot/v2/hook/TESTONLY"


@pytest.fixture
def sent(monkeypatch):
    """已配置 webhook, 发送被截获; 返回截获列表。"""
    calls: list[tuple] = []
    monkeypatch.setattr(preferences, "get_feishu_webhook_url", lambda: URL)
    monkeypatch.setattr(preferences, "get_feishu_webhook_secret", lambda: "")

    def fake(url, title, body, secret=""):
        calls.append((url, title, body))
        return True

    monkeypatch.setattr(webhook_adapter, "send_feishu", fake)
    return calls


def test_not_configured_is_recorded_not_faked(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "get_feishu_webhook_url", lambda: "")
    boom = []
    monkeypatch.setattr(webhook_adapter, "send_feishu", lambda *a, **k: boom.append(1) or True)
    assert on.notify("k", "标题", "正文", data_dir=tmp_path) == on.NOT_CONFIGURED
    assert not boom, "未配置时不能调用发送"
    st = on.status(tmp_path)
    assert st["configured"] is False
    assert st["last"]["result"] == on.NOT_CONFIGURED


def test_sent_then_suppressed_within_cooldown_then_resent(tmp_path, sent, monkeypatch):
    assert on.notify("k", "标题", "正文", key="a", cooldown_s=60, data_dir=tmp_path) == on.SENT
    assert on.notify("k", "标题", "正文", key="a", cooldown_s=60, data_dir=tmp_path) == on.SUPPRESSED
    assert len(sent) == 1
    assert sent[0][1].startswith(on.TITLE_PREFIX)
    assert on.notify("k", "别的", "x", key="b", cooldown_s=60, data_dir=tmp_path) == on.SENT
    real = on.time.time
    monkeypatch.setattr(on.time, "time", lambda: real() + 61)
    assert on.notify("k", "标题", "正文", key="a", cooldown_s=60, data_dir=tmp_path) == on.SENT
    assert len(sent) == 3


def test_failed_send_is_not_deduped_and_retries(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "get_feishu_webhook_url", lambda: URL)
    monkeypatch.setattr(preferences, "get_feishu_webhook_secret", lambda: "")
    results = iter([False, True])
    monkeypatch.setattr(webhook_adapter, "send_feishu", lambda *a, **k: next(results))
    assert on.notify("k", "t", "b", key="a", data_dir=tmp_path) == on.FAILED
    assert on.status(tmp_path)["last"]["result"] == on.FAILED
    assert on.notify("k", "t", "b", key="a", data_dir=tmp_path) == on.SENT


def test_send_exception_never_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "get_feishu_webhook_url", lambda: URL)
    monkeypatch.setattr(preferences, "get_feishu_webhook_secret", lambda: "")

    def raise_(*a, **k):
        raise RuntimeError("网络炸了")

    monkeypatch.setattr(webhook_adapter, "send_feishu", raise_)
    assert on.notify("k", "t", "b", data_dir=tmp_path) == on.FAILED


def test_status_never_leaks_webhook(tmp_path, sent):
    on.notify("k", "t", "b", data_dir=tmp_path)
    assert "TESTONLY" not in repr(on.status(tmp_path))


def _record(monkeypatch):
    got: list[tuple] = []
    monkeypatch.setattr(on, "notify", lambda kind, title, body, **kw: got.append((kind, title, kw)) or on.SENT)
    return got


def test_data_health_run_check_notifies_on_new_alert(tmp_path, monkeypatch):
    from app.services import data_health as dh

    got = _record(monkeypatch)
    health = {"checked_at": "x", "overall": "stale", "items": [
        {"key": "daily_k", "label": "日K", "status": "stale", "reason": "落后2天"}]}
    monkeypatch.setattr(dh, "compute_health", lambda repo, scheduler=None, **k: health)
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    dh.run_check(repo)
    assert [g[0] for g in got] == ["data_health"]
    assert "日K" in got[0][1]
    dh.run_check(repo)
    assert len(got) == 1


def test_run_tracked_failure_notifies(monkeypatch):
    from app.jobs import daily_pipeline as dp

    got = _record(monkeypatch)

    def bad(on_progress=None):
        raise RuntimeError("同步炸了")

    dp._run_tracked(bad, "daily_pipeline_test")
    assert got and got[0][0] == "pipeline" and "daily_pipeline_test" in got[0][1]


def test_ready_or_retry_exhaustion_notifies(tmp_path, monkeypatch):
    from app.services import daily_sync_guard as g

    got = _record(monkeypatch)
    monkeypatch.setattr(g, "day_ready", lambda repo, today: (False, 100, 5200))
    monkeypatch.setattr(g, "schedule_retry", lambda *a, **k: False)
    monkeypatch.setattr("app.services.trade_calendar.is_trading_day", lambda *a, **k: True)
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    assert g.ready_or_retry(None, repo, lambda: None, "j", {}, max_tries=1, delay_min=1,
                            today=date(2026, 10, 21)) is False
    assert got and got[0][0] == "day_not_ready"


def test_alarm_logs_and_dedupes_per_day(tmp_path, sent, caplog):
    import logging

    with caplog.at_level(logging.WARNING):
        assert on.alarm("model_run", "模型运行失败", RuntimeError("库挂了"), data_dir=tmp_path) == on.SENT
        assert on.alarm("model_run", "模型运行失败", RuntimeError("库挂了"), data_dir=tmp_path) == on.SUPPRESSED
    assert "模型运行失败" in caplog.text and "库挂了" in caplog.text
    assert len(sent) == 1 and "库挂了" in sent[0][2]
