from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.services.log_buffer import _JOB_NAMES, _job_cn

PIPELINE = Path(__file__).resolve().parents[1] / "app" / "jobs" / "daily_pipeline.py"


def _registered_job_names() -> list[tuple[str, int]]:
    """解析源码, 返回 [(APScheduler实际job名, 行号)]。"""
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr == "add_job"):
            continue
        explicit = next((kw.value for kw in node.keywords if kw.arg == "name"), None)
        if isinstance(explicit, ast.Constant) and isinstance(explicit.value, str):
            out.append((explicit.value, node.lineno))
            continue
        target = node.args[0] if node.args else None
        if isinstance(target, ast.Name):
            out.append((target.id, node.lineno))
        elif isinstance(target, ast.Lambda):
            out.append(("<lambda>", node.lineno))
    return out


def test_scheduler_registers_jobs():
    """守卫解析本身: 解析不到 job 说明正则/AST 失配, 后面的断言会假通过。"""
    assert len(_registered_job_names()) >= 10


@pytest.mark.parametrize("job_name,lineno", _registered_job_names())
def test_job_name_has_chinese_label(job_name: str, lineno: int):
    assert job_name != "<lambda>", (
        f"daily_pipeline.py:{lineno} 用 lambda 注册 job 且未传 name= —— "
        "APScheduler 会取到 '<lambda>', 日志显示「<lambda>」。请加 name='_xxx_job'。"
    )
    assert job_name in _JOB_NAMES, (
        f"daily_pipeline.py:{lineno} 的 job '{job_name}' 未登记中文名 —— "
        f"日志会直接输出英文函数名。请在 log_buffer._JOB_NAMES 补一条。"
    )


def test_job_cn_strips_apscheduler_decoration():
    """APScheduler 把 job 名连 trigger 描述一起塞进引号, _job_cn 要能净化出函数名。"""
    raw = "start_scheduler.<locals>._barnn_scoring_job (trigger: cron[...], next run at: ...)"
    assert _job_cn(raw) == "NN每日打分调仓"
    assert _job_cn("_control_consistency_job") == "控制面一致性巡检"
    assert _job_cn("完全没登记的东西") == "完全没登记的东西"
