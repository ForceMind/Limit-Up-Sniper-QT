from __future__ import annotations

import os

ALL = "all"
API = "api"
WORKER = "worker"
_VALID = (ALL, API, WORKER)


def role() -> str:
    """当前进程角色。非法值一律退回 `all`(fail-safe: 不认识就跑全套, 不残废)。"""
    r = (os.environ.get("APP_ROLE") or ALL).strip().lower()
    return r if r in _VALID else ALL


def is_all() -> bool:
    return role() == ALL


def is_api() -> bool:
    """处理 HTTP 请求的角色(all 也算 —— all 同时干两边的活)。"""
    return role() in (ALL, API)


def is_worker() -> bool:
    """跑后台任务的角色(all 也算)。"""
    return role() in (ALL, WORKER)


def runs_background() -> bool:
    """是否应当启动调度器/行情轮询/五档/扩展拉取等常驻后台。

    等价于 `is_worker()`, 单独取个名字是为了 main.py 里读起来是意图而不是角色名。
    """
    return is_worker()


def assert_can_write_parquet() -> None:
    '写 parquet 前的守卫: 纯 api 角色禁止写'
    if role() == API:
        raise RuntimeError(
            "APP_ROLE=api 的进程禁止写 parquet: 行情写入必须收进 worker "
            "(见 docs/STATE_INVENTORY.md 表二)。若这是一条合法的请求触发写入, "
            "把它改成向 task_coordinator 提交任务。")


def assert_can_write_news() -> None:
    '写 news/news_ai parquet 前的守卫: 纯 api 角色禁止写(`all` 不受限)'
    if role() == API:
        raise RuntimeError(
            "APP_ROLE=api 的进程禁止写 news/news_ai parquet: 新闻同步/AI分析写入"
            "必须收进 worker(见 docs/ARCHITECTURE_REVIEW_2026-09.md 第五节)。"
            "若这是一条合法的请求触发写入, 把它改成向 job_runner 提交任务。")


def assert_can_write_decision_log() -> None:
    '写决策审计流水前的守卫: 纯 api 角色禁止写(`all` 不受限)'
    if role() == API:
        raise RuntimeError(
            "APP_ROLE=api 的进程禁止写决策审计流水: 决策记录只应在打分/盘中"
            "轮询等 worker 路径产生。若这是一条合法的 api 侧写入需求, 需要先"
            "评估跨进程写入的一致性方案(见架构审查 docs/ARCHITECTURE_REVIEW_"
            "2026-09.md 第五节), 不能直接放开这条守卫。")
