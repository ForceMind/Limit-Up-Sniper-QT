"""数据健康中心接口: 只读体检(各数据集的日期/覆盖率/状态/原因)。逻辑全在 services/data_health.py。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.services import data_health

register_job = data_health.register_job  # 供 main.py 注册定时体检

router = APIRouter(prefix="/api/data", tags=["data"])


@router.get("/health")
def get_data_health(request: Request) -> dict:
    """实时体检一次。每项带 status(ok/degraded/stale/unavailable)与中文 reason; 体检本身失败如实报 unavailable。"""
    repo = request.app.state.repo
    health = data_health.compute_health(repo, getattr(request.app.state, "scheduler", None))
    state = data_health.load_state(repo.store.data_dir)
    for it in health["items"]:
        it["since"] = (state.get(it["key"]) or {}).get("since")
    return health
