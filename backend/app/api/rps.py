"""涨幅轮动矩阵 API。

供「概念分析 → 涨幅RPS轮动」对话框调用。返回最近 N 个交易日的概念涨幅
排名矩阵:每列(日期)各自把所有概念按当天涨幅从高到低排序。
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.services import rps_rotation

router = APIRouter(prefix="/api/rps", tags=["rps"])


@router.get("/rotation")
def get_rotation(
    request: Request,
    days: int = Query(12, ge=7, le=30, description="最近 N 个交易日(7-30)"),
) -> dict:
    '概念涨幅轮动矩阵'
    return rps_rotation.build_rps_rotation(request.app.state.repo, days)


@router.get("/rotation_stages")
def get_rotation_stages(
    request: Request,


    days: int = Query(20, ge=7, le=30, description="矩阵取数窗口（交易日）"),
    limit: int = Query(20, ge=5, le=50, description="每个阶段最多返回几个概念"),
) -> dict:
    """由已配置的分类器返回阶段和排名，未安装时返回不可用状态。"""
    return rps_rotation.classify_rotation_stages(request.app.state.repo, days, limit)
