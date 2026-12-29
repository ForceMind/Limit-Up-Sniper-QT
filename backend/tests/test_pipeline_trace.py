"""手动管道阶段轨迹: 阶段切换必记、同阶段按间隔限频、重启后可读、写失败不外抛。"""

from __future__ import annotations

from app.services import pipeline_trace as pt


def test_records_stage_changes_and_rate_limits_same_stage(tmp_path):
    t = [100.0]
    cb = pt.make_callback(tmp_path, clock=lambda: t[0])
    cb("sync_daily", 12, "获取日K")
    t[0] += 5
    cb("sync_daily", 20, "批次 3/56")
    t[0] += 40
    cb("sync_daily", 30, "批次 20/56")
    cb("compute_enriched", 50, "增量计算")
    tail = pt.read_tail(tmp_path)
    assert [r["stage"] for r in tail] == ["sync_daily", "sync_daily", "compute_enriched"]
    assert tail[0]["msg"] == "获取日K" and "rss_mb" in tail[0]


def test_read_tail_empty_and_corrupt_lines(tmp_path):
    assert pt.read_tail(tmp_path) == []
    (tmp_path / pt.FILE).write_text('{"stage": "a"}\n{坏行\n{"stage": "b"}\n', encoding="utf-8")
    assert [r["stage"] for r in pt.read_tail(tmp_path)] == ["a", "b"], (
        "坏行跳过, 不能让诊断任务整个失败"
    )


def test_write_failure_is_swallowed(tmp_path):
    cb = pt.make_callback(tmp_path / "不存在的目录")
    cb("x", 1, "m")
