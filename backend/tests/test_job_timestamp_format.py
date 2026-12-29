from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from app.services import pipeline_jobs


_VALID = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")

_TS_FIELDS = ("started_at", "finished_at", "updated_at")


def _assert_parsable(value: str, where: str) -> None:
    assert value, f"{where} 时间戳为空"
    assert _VALID.match(value), f"{where} 时间戳格式非法: {value!r}"

    datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_utc_now_helper_is_valid_iso():
    """生成时间戳的工具函数本身必须产出合法值。"""
    assert hasattr(pipeline_jobs, "_utc_now"), "缺少统一的时间戳工具, 7 处各拼各的才出的这个 bug"
    _assert_parsable(pipeline_jobs._utc_now(), "_utc_now()")


def test_no_double_timezone_marker_in_source():
    '源码**代码行**里不许再出现 `isoformat(...) + "Z"` 这种拼法'
    src = Path(pipeline_jobs.__file__).read_text(encoding="utf-8")
    code_lines = [ln for ln in src.splitlines()
                  if not ln.lstrip().startswith("#") and "⚠️" not in ln and "`" not in ln]
    bad = re.findall(r'isoformat\([^)]*\)\s*\+\s*"Z"', "\n".join(code_lines))
    assert not bad, f"仍有 {len(bad)} 处 isoformat()+\"Z\" 拼法(会产生 +00:00Z)"


@pytest.fixture
def store(tmp_path):
    """独立 JobStore, 落盘到临时目录, 不碰真实 data/job_store。"""
    return pipeline_jobs.JobStore(store_dir=tmp_path / "job_store")


def _read(store, jid):
    return json.loads((Path(store._store_dir) / f"{jid}.json").read_text(encoding="utf-8"))


def test_created_job_timestamps_are_parsable(store):
    """真跑一遍任务生命周期, 落盘的每个时间字段都要能被浏览器解析。"""
    jid, _ = store.create(task_type="pipeline", idempotency_key="t1")
    store.start(jid)
    store.succeed(jid, {"ok": True})

    j = _read(store, jid)
    for f in _TS_FIELDS:
        if j.get(f):
            _assert_parsable(j[f], f"落盘字段 {f}")


def test_log_entry_timestamps_are_parsable(store):
    """进度日志每条的时间也要合法 —— 界面上正是这些行显示 Invalid Date。"""
    jid, _ = store.create(task_type="pipeline", idempotency_key="t2")
    store.start(jid)
    store.progress(jid, "同步个股维表", 12, "同步个股维表…")
    store.succeed(jid, {"ok": True})

    j = _read(store, jid)
    logs = j.get("log") or []
    assert logs, "没有写进度日志"
    for i, e in enumerate(logs):
        _assert_parsable(e.get("ts", ""), f"日志第{i}条 ts")
