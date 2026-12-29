"""盘后管道 API — 异步触发 + 进度跟踪。"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from app.api.data import invalidate_storage_cache
from app.jobs import daily_pipeline
from app.services import task_coordinator
from app.services.job_runner import QUEUE_QUERY_PREFIX
from app.services.task_manager import TaskContext, job_store, task_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])

# 队列台账的路由路径直接从 job_runner 的常量推出来, 而不是各写一遍字符串:
# 提交回执里的提示语用的就是那个常量, 两边同源才不会一改就指向 404(评审 R7)。
# 推不出来就在 import 期炸掉 —— 这属于接线错误, 静默启动比启动失败危险得多。
if not QUEUE_QUERY_PREFIX.startswith(router.prefix + "/"):
    raise RuntimeError(
        f"队列查询前缀 {QUEUE_QUERY_PREFIX} 不在本路由 {router.prefix} 之下, 无法注册")
_QUEUE_PATH = QUEUE_QUERY_PREFIX[len(router.prefix):]


@router.post("/run")
async def run_now(request: Request) -> dict:
    '异步触发盘后管道,立即返回 job_id'
    repo = request.app.state.repo
    capset = request.app.state.capabilities

    def run_pipeline(ctx: TaskContext) -> dict:
        # ctx.progress 内含取消检查(置位则抛 TaskCancelled, 框架转 cancelled)
        try:
            result = daily_pipeline.run_now(repo, capset, on_progress=ctx.progress)
            repo.refresh_cache()
            return result
        finally:
            invalidate_storage_cache()

    job_id, reused = task_manager.submit("pipeline", run_pipeline, idempotency_key="pipeline")
    return {"job_id": job_id, "reused": reused}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    j = job_store.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="job not found")
    return j


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    '请求取消一个 running/pending 的 job(协作式)'
    j = job_store.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="job not found")
    if j["status"] not in ("running", "pending"):
        raise HTTPException(status_code=400, detail=f"job status is {j['status']}, cannot cancel")
    status = job_store.request_cancel(job_id)
    return {"job_id": job_id, "status": status}


@router.get("/jobs")
def list_jobs(limit: int = 20) -> dict:
    return {
        "active_id": job_store.active_id(),
        "jobs": job_store.list_recent(limit=limit),
    }


@router.get(_QUEUE_PATH + "/{job_id}")
def get_queue_job(request: Request, job_id: str) -> dict:
    """查 submitted_jobs 队列里的一个任务(submit_or_run 的回执 id 用这里查)。"""
    data_dir = request.app.state.repo.store.data_dir
    j = task_coordinator.get_job(data_dir, job_id)
    if not j:
        raise HTTPException(status_code=404, detail="job not found")
    return {**j, "store": "submitted_jobs"}


@router.get(_QUEUE_PATH)
def list_queue_jobs(request: Request, status: str = "", limit: int = 50) -> dict:
    """列队列任务(可按 status 过滤: pending/running/done/failed)。"""
    data_dir = request.app.state.repo.store.data_dir
    return {
        "store": "submitted_jobs",
        "jobs": task_coordinator.list_jobs(data_dir, status=status, limit=limit),
    }
