from __future__ import annotations

import logging
import os
import time

from fastapi import APIRouter, Body, Header, HTTPException, Request

from app.api.remote.transfer import router as transfer_router

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/remote", tags=["remote"])

# 公共层(分层 Phase 1.2): 名字全部 re-export, 既有 `from app.api.remote import _check`
# 与 monkeypatch.setattr(remote, "_check", ...) 路径不变。噪音注释见 common.py。
from app.api.remote.common import (
    _BACKUP_ALLOWED_PARTS as _BACKUP_ALLOWED_PARTS,
)
from app.api.remote.common import (
    _HEAVY_DIAG_LOCKS as _HEAVY_DIAG_LOCKS,
)
from app.api.remote.common import (
    _RESULT_HEAD_CHARS as _RESULT_HEAD_CHARS,
)
from app.api.remote.common import (
    _RESULT_TAIL_CHARS as _RESULT_TAIL_CHARS,
)
from app.api.remote.common import (
    _SYNC_LOCK as _SYNC_LOCK,
)
from app.api.remote.common import (
    _SYNC_STATE as _SYNC_STATE,
)
from app.api.remote.common import (
    RESULT_NAME as RESULT_NAME,
)
from app.api.remote.common import (
    TRIGGER_NAME as TRIGGER_NAME,
)
from app.api.remote.common import (
    _attach_names_remote as _attach_names_remote,
)
from app.api.remote.common import (
    _check as _check,
)
from app.api.remote.common import (
    _claim_sync as _claim_sync,
)
from app.api.remote.common import (
    _configured_key as _configured_key,
)
from app.api.remote.common import (
    _data_dir as _data_dir,
)
from app.api.remote.common import (
    _head_tail as _head_tail,
)
from app.api.remote.common import (
    _release_sync as _release_sync,
)
from app.api.remote.common import (
    _require_network_remote as _require_network_remote,
)
from app.api.remote.common import (
    _start_sync_worker as _start_sync_worker,
)
from app.api.remote.common import (
    _submit_remote as _submit_remote,
)

router.include_router(transfer_router)


@router.post("/update")
def trigger_update(request: Request, x_api_key: str | None = Header(default=None)):
    """显式启用后，仅写入本地更新请求，交由用户配置的处理程序读取。"""
    _check(x_api_key, request)
    if os.getenv("QT_ENABLE_UPDATE_TRIGGER") != "1":
        raise HTTPException(status_code=503, detail="未启用本地更新处理程序")
    trigger = _data_dir(request) / TRIGGER_NAME
    trigger.write_text(str(int(time.time())), encoding="utf-8")
    logger.info("远程更新已触发")
    return {
        "status": "ok",
        "message": "已提交本地更新请求，请查看更新状态。",
    }


@router.get("/status")
def status(request: Request, x_api_key: str | None = Header(default=None)):
    '查看远程更新是否启用 + 上次更新结果 + 推送通道计数(**只读**)'
    _check(x_api_key, request)
    dd = _data_dir(request)
    trigger = dd / TRIGGER_NAME
    result = dd / RESULT_NAME
    from app.api.intraday import channel_stats
    return {
        "enabled": os.getenv("QT_ENABLE_UPDATE_TRIGGER") == "1",
        "pending": trigger.exists(),
        "last_result": _head_tail(result.read_text(encoding="utf-8"),
                                  _RESULT_HEAD_CHARS, _RESULT_TAIL_CHARS)
                       if result.exists() else "",
        # 判"还有没有人回退 SSE": sse_opened 长期为 0 才有资格删 SSE 端点。
        "push_channels": channel_stats(),
    }


@router.post("/task")
def run_task(request: Request, payload: dict = Body(default_factory=dict),
             x_api_key: str | None = Header(default=None)):
    '远程执行白名单管理任务(X-API-Key 授权), 让助手无需管理密码即可运维'
    _check(x_api_key, request)
    body = payload or {}
    task = (request.query_params.get("task") or body.get("task") or "").strip()

    # P4-1: 未知任务在**进链之前**就拒绝 —— 原来要一路穿过 57 个 if 才在链尾
    # 报 400, 中间任何一个分支的副作用(建 ModelStore、取 engine)都白做了。
    # 注册表同时是"新增任务必须表态"的入口, 见 registry 模块头。
    from app.api.remote import registry as _reg
    if task and not _reg.is_known(task):
        raise HTTPException(status_code=400, detail=f"未知任务: {task}")

    _heavy_lock = _HEAVY_DIAG_LOCKS.get(task)
    if _heavy_lock is not None and not _heavy_lock.acquire(blocking=False):
        raise HTTPException(status_code=429,
                            detail=f"已有一个 {task} 在运行(分钟级 AI 诊断, 并发只会两败俱伤), 请等它结束")
    try:
        return _run_task_body(request, payload, x_api_key, task, _heavy_lock)
    finally:
        if _heavy_lock is not None:
            _heavy_lock.release()


def _run_task_body(request, payload, x_api_key, task, _heavy_lock):
    body = payload or {}
    from app.services.quant_models import ModelStore
    store = ModelStore(request.app.state.repo.store.data_dir)
    dd = request.app.state.repo.store.data_dir
    eng = request.app.state.strategy_engine

    def _q(name, default):
        return request.query_params.get(name, body.get(name, default))

    # P4-1 增量B: 已搬进 tasks/ 包的任务走注册表分发, 未搬的继续走下面的 if 链。
    # 分批搬迁期间两种形态并存 —— tests/test_remote_tasks_migration.py 的棘轮
    # 保证"搬走的必从链里消失、链里的必没被重复注册"。
    from app.api.remote import tasks as _tasks
    _handler = _tasks.dispatch(task)
    if _handler is not None:
        ctx = _tasks.Ctx(request=request, body=body, task=task,
                         store=store, dd=dd, eng=eng, q=_q)


        from app.api.remote.registry import REGISTRY as _REG
        _spec = _REG.get(task)
        if _spec is not None and _spec.writes:
            from app.services import ops_audit as _ops
            try:
                _res = _handler(ctx)
            except Exception as _e:
                _ops.record(dd, actor="remote_api", action=f"task:{task}",
                            detail=dict(body), ok=False, error=str(_e))
                raise
            _ops.record(dd, actor="remote_api", action=f"task:{task}",
                        detail=dict(body))
            return _res
        return _handler(ctx)

    raise HTTPException(status_code=400, detail=f"未知任务: {task}")


@router.get("/backup")
def backup_download(request: Request, x_api_key: str | None = Header(default=None),
                    parts: str = "news,models,paper,model_actions,user_data,lhb,ai_audit"):

    import os as _os
    import tarfile
    import tempfile

    from fastapi.responses import FileResponse as _FR
    from starlette.background import BackgroundTask

    _check(x_api_key, request)
    dd = _data_dir(request)
    want = [p.strip() for p in parts.split(",") if p.strip()]
    tmp = tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False)
    tmp.close()
    dd_real = _os.path.realpath(dd)
    with tarfile.open(tmp.name, "w:gz") as tar:
        if want == ["all"]:
            def keep_live(m):
                return None if m.name.startswith("data/.qt-") else m

            tar.add(dd, arcname="data", filter=keep_live)
        else:
            for sub in want:
                # 安全: 只允许固定白名单子目录, 拒任意路径(防 ../ 打包 data 外文件)
                if sub not in _BACKUP_ALLOWED_PARTS or "/" in sub or ".." in sub:
                    logger.warning("backup 拒绝非白名单 part: %s", sub)
                    continue
                p_ = dd / sub
                # containment 双保险: 解析后仍在 dd 内
                if not _os.path.realpath(p_).startswith(dd_real + _os.sep):
                    continue
                if p_.exists():
                    tar.add(p_, arcname=f"data/{sub}")
            # 顶层配置类小文件(follows等)
            for f in dd.glob("*.json"):
                tar.add(f, arcname=f"data/{f.name}")
    size_mb = _os.path.getsize(tmp.name) / 1e6
    logger.info("backup 打包完成: %.1fMB parts=%s", size_mb, parts)
    from datetime import date as _d
    # 发送后删临时 tar(BackgroundTask), 防长期积累磁盘垃圾。
    return _FR(tmp.name, media_type="application/gzip",
               filename=f"qt-backup-{_d.today().isoformat()}.tar.gz",
               background=BackgroundTask(lambda: _os.path.exists(tmp.name) and _os.unlink(tmp.name)))


def _migrate_extract_and_swap(tar_path: str, dd: str, cancelled=None) -> dict:
    '把迁移 tar 安全展开到数据目录(评审R5 #7): 先解到 staging, 全部解完再按顶层 part'
    import os as _os
    import shutil
    import tarfile

    def _rm(p: str) -> None:
        if _os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
        elif _os.path.exists(p):
            try:
                _os.unlink(p)
            except OSError:
                pass

    dd_real = _os.path.realpath(dd)
    staging = _os.path.join(dd_real, ".migrate_staging")
    _rm(staging)
    _os.makedirs(staging, exist_ok=True)
    staging_real = _os.path.realpath(staging)

    parts: set[str] = set()
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            for m in tar.getmembers():
                if not (m.isreg() or m.isdir()):   # 拒 symlink/hardlink/device(逃逸)
                    logger.warning("迁移跳过非常规成员: %s (type=%s)", m.name, m.type)
                    continue
                if not m.name.startswith("data/") or ".." in m.name:
                    continue
                rel = m.name[len("data/"):].lstrip("/")
                if not rel or rel.split("/", 1)[0].startswith(".qt-"):
                    continue
                dest = _os.path.realpath(_os.path.join(staging_real, rel))
                if dest != staging_real and not dest.startswith(staging_real + _os.sep):
                    logger.warning("迁移拒绝越界目标: %s → %s", m.name, dest)
                    continue
                m.name = rel
                tar.extract(m, staging_real)
                top = rel.split("/", 1)[0]
                if top:
                    parts.add(top)

        if cancelled is not None and cancelled():
            raise RuntimeError("迁移已取消(切换前), live 数据未改动")

        # ── 原子切换: 每个顶层 part 独立 rename(原子); 失败回滚该 part ──
        swapped: list[str] = []
        # 整体事务(评审R6 #6): 记录每个"live已移入bak"的 part, 任一步失败则**逆序恢复全部**,
        # 含正在失败的那个 part 自己(它的 live 已进 bak 但 staging→live 未完成)。不留新旧混合。
        touched: list[tuple[str, str, str, bool]] = []   # (part, dst, bak, had_dst)
        try:
            for part in sorted(parts):
                src = _os.path.join(staging_real, part)
                dst = _os.path.join(dd_real, part)
                bak = _os.path.join(dd_real, part + ".migbak")
                if not _os.path.exists(src):
                    continue
                _rm(bak)
                had_dst = _os.path.exists(dst)
                if had_dst:
                    _os.replace(dst, bak)      # live part → bak(原子)
                touched.append((part, dst, bak, had_dst))   # 记录**在** staging→live 之前
                _os.replace(src, dst)          # staging part → live(原子)
                swapped.append(part)
        except Exception:
            # 逆序回滚所有 touched(含失败part): 有bak→删新dst恢复bak; 无bak→删切进去的dst
            for part, dst, bak, had_dst in reversed(touched):
                try:
                    if had_dst and _os.path.exists(bak):
                        _rm(dst)
                        _os.replace(bak, dst)
                    elif not had_dst:
                        _rm(dst)
                except Exception:
                    logger.warning("迁移回滚 part 失败: %s", part)
            raise
        # 全部成功后再删各 part 的 bak
        for part in swapped:
            _rm(_os.path.join(dd_real, part + ".migbak"))
        return {"parts": sorted(parts), "swapped": swapped}
    finally:
        _rm(staging)


@router.post("/migrate_pull")
def migrate_pull(request: Request, payload: dict = Body(default_factory=dict),
                 x_api_key: str | None = Header(default=None)):

    from app.services.task_manager import TaskContext, task_manager

    _check(x_api_key, request)
    if "operation" in payload:
        from app.api.remote.transfer import run_operation
        _check(x_api_key)
        return run_operation(_data_dir(request), payload)
    src = str(payload.get("source_url") or "").rstrip("/")
    skey = str(payload.get("source_key") or "")
    parts = str(payload.get("parts") or "news,models,paper,model_actions,user_data,lhb,ai_audit")
    if not src or not skey:
        raise HTTPException(status_code=400, detail="缺 source_url / source_key")
    dd = _data_dir(request)

    def _migrate_fn(ctx: TaskContext):
        import os as _os
        import tempfile

        import httpx
        ctx.progress("migrate", 5, f"从 {src} 拉取…")
        tmp = tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False)
        try:
            n = 0
            with httpx.Client(timeout=3600) as client:
                with client.stream("GET", f"{src}/api/remote/backup",
                                   params={"parts": parts},
                                   headers={"X-API-Key": skey}) as r:
                    if r.status_code != 200:
                        raise RuntimeError(f"迁移拉取失败 HTTP {r.status_code}")
                    for chunk in r.iter_bytes(1 << 20):
                        tmp.write(chunk); n += len(chunk)
            tmp.close()
            ctx.progress("migrate", 60, f"下载完成 {n/1e6:.1f}MB, 解包到 staging…")
            # staging + 原子切换(评审R5 #7): 中断/损坏/取消都不半覆盖 live 数据
            res = _migrate_extract_and_swap(tmp.name, dd, cancelled=ctx.cancelled)
            ctx.progress("done", 100, "迁移完成, 数据已原子切换")
            return {"downloaded_mb": round(n / 1e6, 1), **res}
        finally:
            try:
                _os.path.exists(tmp.name) and _os.unlink(tmp.name)   # 清临时tar
            except Exception:
                pass

    job_id, reused = task_manager.submit("migrate", _migrate_fn, idempotency_key="migrate")
    if reused:
        return {"status": "busy", "job_id": job_id, "note": "已有后台任务在运行, 请稍后再迁"}
    return {"status": "started", "job_id": job_id, "note": "已开始从旧服务器拉取数据, 进度看系统日志"}
