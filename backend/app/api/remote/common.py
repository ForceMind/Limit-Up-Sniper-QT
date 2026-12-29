from __future__ import annotations

import hmac
import logging
import os
import threading
from pathlib import Path

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)


def _require_network_remote(network_id) -> str:

    nid = str(network_id or "").strip()
    if not nid:
        raise HTTPException(status_code=400, detail="缺少 network_id")
    if not nid.startswith("net_"):
        raise HTTPException(
            status_code=400,
            detail=f"network_id 非法: {nid!r} —— 这里要的是**网络id**(形如 net_xxx, "
                   f"走 nn_networks 任务取), 不是 model_id。网络级实时数据不属于"
                   f"任何单个资金档模型。")
    return nid


def _attach_names_remote(request: Request, rows: list) -> None:
    '给打分行补股票名(与 qtadmin._attach_names 同口径)'
    if not rows:
        return
    try:
        from app.services.stock_names import resolve_stock_names
        codes = {str(r.get("symbol") or "").split(".")[-1] for r in rows if isinstance(r, dict)}
        codes.discard("")
        if not codes:
            return
        names = resolve_stock_names(request.app.state.repo, sorted(codes))
        for r in rows:
            if isinstance(r, dict):
                r["name"] = names.get(str(r.get("symbol") or "").split(".")[-1], "")
    except Exception:
        logger.debug("打分行补名失败(不阻断)", exc_info=True)

_SYNC_STATE = {"running": False}   # 数据同步防重入(dict避免global声明顺序坑)
_SYNC_LOCK = threading.Lock()      # 保护 _SYNC_STATE 的检查+置位原子性


_HEAVY_LOCK_TASKS = ("ai_effort_probe", "ai_diagnose_replay")
_HEAVY_DIAG_LOCKS: dict[str, threading.Lock] = {
    name: threading.Lock() for name in _HEAVY_LOCK_TASKS
}


def _claim_sync() -> bool:
    '原子占位: 未在跑则置为运行中并返回 True; 已在跑返回 False'
    with _SYNC_LOCK:
        if _SYNC_STATE["running"]:
            return False
        _SYNC_STATE["running"] = True
        return True


def _release_sync() -> None:
    with _SYNC_LOCK:
        _SYNC_STATE["running"] = False


def _start_sync_worker(fn) -> None:
    '启动已占位的同步 worker; 线程 start() 失败时释放占位, 避免永久 already_running'
    try:
        threading.Thread(target=fn, daemon=True).start()
    except Exception:
        _release_sync()
        raise

TRIGGER_NAME = ".remote-update-trigger"
RESULT_NAME = ".remote-update-result"

# 备份可打包的固定白名单子目录(business data)。传其他值一律拒 —— 防路径穿越打包 data 外文件。
_BACKUP_ALLOWED_PARTS = frozenset({
    "news", "models", "paper", "model_actions", "user_data", "lhb", "ai_audit",
    "job_store", "strategies", "watchlist", "evolution_runs", "ai_cache", "alerts",
})


def _submit_remote(task: str, task_type: str, fn, note: str) -> dict:
    '把 remote 后台作业交给 TaskManager(M2): 拿到 job_id/状态/错误可见/可取消'
    from app.services.task_manager import task_manager
    job_id, reused = task_manager.submit(task_type, fn)
    if reused:
        return {"task": task, "status": "busy", "job_id": job_id,
                "note": "已有后台任务在运行(单worker串行防并发写), 请等它完成后再试"}
    return {"task": task, "status": "started", "job_id": job_id, "note": note}


def _configured_key() -> str:
    return (os.getenv("REMOTE_API_KEY") or "").strip()


def _check(x_api_key: str | None, request: Request | None = None) -> None:
    """鉴权: 有效 X-API-Key 或 已登录的管理会话(设置页一键更新用)。"""
    key = _configured_key()
    if key and x_api_key and hmac.compare_digest(x_api_key.strip(), key):
        return
    if request is not None:
        try:
            from app.api.auth import COOKIE_NAME
            from app.services import auth as auth_service
            token = request.cookies.get(COOKIE_NAME)
            if token and auth_service.is_valid_session(token):
                return
        except Exception:
            pass
    if not key:
        raise HTTPException(status_code=403, detail="远程更新未启用(未配置 REMOTE_API_KEY)")
    raise HTTPException(status_code=401, detail="X-API-Key 无效")


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.repo.store.data_dir)


_RESULT_HEAD_CHARS = 600
_RESULT_TAIL_CHARS = 2400


def _head_tail(text: str, head: int, tail: int) -> str:
    '截断长文本时**头尾都留**, 不只取开头'
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return (f"{text[:head]}\n...(省略中间 {omitted} 字符, 完整日志见服务器 "
            f"data/{RESULT_NAME})...\n{text[-tail:]}")
