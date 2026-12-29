"""用户端快照契约补齐(#1/#2): jobs.scheduler(交易时段/下次新闻) + logs(运行日志)。"""
from __future__ import annotations

import logging
import types
from datetime import datetime

from app.api.compat import _logs_payload, _scheduler_payload
from app.services import log_buffer


def _fake_request(scheduler=None, tmp_path=None):
    state = types.SimpleNamespace(
        repo=types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path)),
        scheduler=scheduler,
    )
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state), state=types.SimpleNamespace())


def test_scheduler_payload_has_contract_fields(tmp_path):
    class _Job:
        next_run_time = datetime(2026, 7, 14, 16, 35)

    class _Sched:
        def get_job(self, _id):
            return _Job()

    p = _scheduler_payload(_fake_request(_Sched(), tmp_path))
    assert set(p) >= {"enabled", "status", "market_open", "next_news_fetch_at"}
    assert p["enabled"] is True
    assert isinstance(p["market_open"], bool)
    assert p["next_news_fetch_at"].startswith("2026-07-14T16:35")


def test_scheduler_payload_without_scheduler(tmp_path):
    p = _scheduler_payload(_fake_request(None, tmp_path))
    assert p["enabled"] is False and p["status"] == "未启动"


def test_logs_payload_maps_categories_and_stages():
    log_buffer.install()
    lg = logging.getLogger("app.services.news_sync")
    lg.setLevel(logging.INFO)
    lg.info("qt news sync: 123 total 已同步")
    lg.warning("qt news sync failed: boom")
    logging.getLogger("app.api.auth").info("登录成功")

    items = _logs_payload(limit=50)["items"]
    assert items, "应有映射后的日志"
    jobs = {it["job"] for it in items}
    assert "news_fetch" in jobs
    assert all(it["job"] in {"news_fetch", "ai_analysis", "market_sync",
                             "trade_cycle", "lhb_sync"} for it in items)

    stages = {it["message"][:20]: it["stage"] for it in items}
    assert any(st == "error" for st in stages.values())
    assert any(st == "finish" for st in stages.values())

    assert all(it.get("ts") and it.get("message") is not None for it in items)
