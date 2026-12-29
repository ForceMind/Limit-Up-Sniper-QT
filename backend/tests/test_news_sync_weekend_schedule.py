from __future__ import annotations

import ast
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1] / "app" / "jobs" / "daily_pipeline.py"


def _job_day_of_week() -> dict[str, str]:

    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_job"):
            continue
        job_id = next((kw.value.value for kw in node.keywords
                       if kw.arg == "id" and isinstance(kw.value, ast.Constant)), None)
        trigger = next((kw.value for kw in node.keywords if kw.arg == "trigger"), None)
        if job_id is None or trigger is None:
            continue
        if not (isinstance(trigger, ast.Call) and isinstance(trigger.func, ast.Name)
                and trigger.func.id == "CronTrigger"):
            continue
        dow = next((kw.value.value for kw in trigger.keywords
                    if kw.arg == "day_of_week" and isinstance(kw.value, ast.Constant)), None)
        if dow is not None:
            out[job_id] = dow
    return out


def test_lhb_sync_stays_trading_days_only():
    """龙虎榜: 东财交易所数据周末不产生, mon-fri 门控合理, 不应被误改成 7x24。"""
    assert _job_day_of_week()["qt_data_sync"] == "mon-fri"


def test_news_sync_runs_every_day():
    """新闻: 快讯周末照常发布, 必须与龙虎榜拆开跑 7x24, 否则 AI 分析 job 周末无米下炊。"""
    assert _job_day_of_week()["qt_news_sync"] == "*"
