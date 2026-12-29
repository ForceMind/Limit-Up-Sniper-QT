"""Only fixed QT transfer operations. Never persist the source key or arbitrary input."""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse

from app.api.remote.common import _check, _data_dir, _submit_remote
from app.services import qt_transfer as qt

router = APIRouter()
_lock = threading.Lock()


def _mounted():
    if not qt.mounted():
        raise HTTPException(409, "迁移专用挂载未就绪")
    qt.ROOT.chmod(0o700)


@router.get("/transfer")
def inspect(request: Request, x_api_key: str | None = Header(default=None), job: str = ""):
    _check(x_api_key)
    if not job:
        return qt.inspect_node(Path(_data_dir(request)))
    from app.services.task_manager import task_manager

    record = task_manager.get(job) if re.fullmatch("[0-9a-f]{10}", job) else None
    if not record or record["type"] not in ("transfer_snapshot", "transfer_stage"):
        raise HTTPException(404, "找不到此迁移任务")
    error = record.get("error") or ""
    return {k: record.get(k) for k in ("id", "type", "status", "stage", "progress", "result")} | {
        "error": error if re.fullmatch("[a-z_]{1,48}", error) else None
    }


@router.get("/transfer/export/{ref}")
def export_snapshot(ref: str, request: Request, x_api_key: str | None = Header(default=None)):
    _check(x_api_key)
    _mounted()
    try:
        m = qt.metadata(ref)
        valid = m["role"] == "export"
    except (ValueError, OSError, KeyError):
        valid = False
    if not valid:
        raise HTTPException(404, "无此临时导出")
    part = re.fullmatch(r"bytes=(\d{1,16})-(\d{1,16})", request.headers.get("range", ""))
    if not part or not (
        0 <= int(part[1]) <= int(part[2]) < min(m["size"], int(part[1]) + 8 * qt.BLOCK)
    ):
        raise HTTPException(416, "需要有效分段")
    return FileResponse(
        qt.artifact(ref),
        media_type="application/octet-stream",
        headers={"Cache-Control": "private, no-store, no-transform"},
    )


def run_operation(dd, body):
    from app.services.task_manager import task_manager

    _mounted()
    action = body.get("operation")
    if (
        action not in ("export", "recovery", "stage", "apply", "rollback", "release_export")
        or body.get("confirm") != action
    ):
        raise HTTPException(400, "操作或确认不正确")

    def work(ctx):
        try:
            if action == "stage":
                return qt.stage(dd, body, ctx)
            return qt.snapshot(dd, action, ctx)
        except Exception as exc:
            reason = (
                str(exc)
                if type(exc) is ValueError and re.fullmatch("[a-z_]{1,48}", str(exc))
                else "transfer_failed"
            )
            logging.getLogger(__name__).warning(
                "QT transfer %s failed (%s)", action, type(exc).__name__
            )
            raise RuntimeError(reason) from None

    with _lock:
        if task_manager.has_active() or (dd / ".remote-update-trigger").exists():
            raise HTTPException(409, "已有任务")
        try:
            if action in ("apply", "rollback"):
                return qt.queue_switch(dd, action, body["id"], body["sha256"])
            qt.check(
                qt.read_state()["state"] not in ("apply", "rollback", "moving", "installing"),
                "switch_busy",
            )
            if action == "release_export":
                ref = body["id"]
                m = qt.metadata(ref)
                qt.check(m["role"] == "export" and m["sha256"] == body["sha256"], "mismatch")
                path = qt.artifact(ref)
                path.unlink()
                path.with_suffix(".json").unlink()
                return {"released": True}
            if action == "stage":
                if not body.get("source_key") or not body.get("source_url"):
                    raise HTTPException(400, "缺少来源")
                return _submit_remote("stage", "transfer_stage", work, "校验后暂存，不自动切换")
            return _submit_remote(action, "transfer_snapshot", work, "生成并验证服务器本地快照")
        except (ValueError, OSError, KeyError, TypeError):
            raise HTTPException(409, "迁移状态或校验信息不匹配") from None
