'统一后台任务管理器(规范导入路径)'
from __future__ import annotations

from app.services.pipeline_jobs import (
    JobStore,
    PipelineCancelled,
    TaskCancelled,
    TaskContext,
    TaskManager,
    job_store,
    task_manager,
)

__all__ = [
    "JobStore",           # 兼容别名(旧代码)
    "PipelineCancelled",  # 兼容别名(旧代码)
    "TaskCancelled",
    "TaskContext",
    "TaskManager",
    "job_store",
    "task_manager",
]
