'异步盘后管道任务注册表 — 每个 job 独立 JSON 文件'
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as _futures_wait
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.services.safe_ids import UnsafeEntityId, safe_entity_file

logger = logging.getLogger(__name__)

# cancelling = 已请求取消, 等 worker 协作退出; cancelled = worker 确认退出后的终态;
# interrupted = 进程重启时遗留的活跃任务(非任务本身出错, 见 TaskManager 设计 M5)。
JobStatus = Literal["pending", "running", "cancelling", "cancelled",
                    "succeeded", "failed", "interrupted"]
_ACTIVE_STATES = ("pending", "running", "cancelling")


class PipelineCancelled(Exception):
    """协作式取消信号: emit/进度回调在取消事件置位时抛出, 使 worker 尽快退出。"""


# TaskManager 泛化(M1): 通用取消信号别名 —— 各任务类型统一抛此(与 PipelineCancelled 同源)。
TaskCancelled = PipelineCancelled

# 通用任务执行后端(单进程, 与旧 pipeline _long_task_executor 同规格 max_workers=2)。
# 全局单活跃语义下同时最多一个任务, 2 worker 留余量给复用检测/收尾。
_TASK_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="task")


TASK_SHUTDOWN_GRACE_S = 5.0


def _utc_now() -> str:
    'UTC 时间戳, 合法 ISO8601(末尾只带一个 Z)'
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_ts(ts: str | None) -> str | None:
    '把**已存下来的**历史时间戳修回合法 ISO8601'
    if not ts:
        return None
    s = str(ts).strip()
    for bad, good in (("+00:00Z", "Z"), ("+0000Z", "Z")):
        if s.endswith(bad):
            s = s[: -len(bad)] + good
    try:
        datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return s


def _default_store_dir() -> Path:
    from app.config import settings
    return settings.data_dir / "job_store"


_STORE_DIR = _default_store_dir()


class JobStore:
    def __init__(self, max_jobs: int = 50, store_dir: Path = _STORE_DIR) -> None:
        self._max_jobs = max_jobs
        self._store_dir = store_dir
        self._active_jobs: dict[str, dict[str, Any]] = {}   # running/pending/cancelling
        self._active_id: str | None = None
        self._lock = threading.Lock()
        self._maintenance = False   # 维护模式(数据清理): 拒绝新任务
        # 运行时对象(不可序列化, 与 job 数据分开): 取消事件 + worker future
        self._cancel_events: dict[str, threading.Event] = {}
        self._futures: dict[str, Any] = {}
        self._store_dir.mkdir(parents=True, exist_ok=True)


    def mark_orphans_interrupted(self) -> None:
        '上个进程遗留的活跃记录(running/cancelling/pending, 由 start() 持久化)'
        for f in self._store_dir.glob("*.json"):
            try:
                j = json.loads(f.read_text("utf-8"))
            except Exception:
                continue
            if j.get("status") in _ACTIVE_STATES:
                j["status"] = "interrupted"
                j["finished_at"] = _utc_now()
                j["error"] = "进程重启中断(部署/崩溃), 任务未完成, 可重跑"
                try:
                    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
                    logger.info("孤儿任务 %s(%s) 标记 interrupted", j.get("id"), j.get("type"))
                except Exception:
                    pass

    # ===== persistence =====

    def _job_path(self, job_id: str) -> Path:
        'job_id → job 文件路径'
        return safe_entity_file(self._store_dir, job_id, entity_name="job_id")

    def _write_file(self, job: dict[str, Any]) -> None:
        """将终态 job 写入独立 JSON 文件。"""
        try:
            path = self._job_path(job["id"])
            path.write_text(
                json.dumps(job, ensure_ascii=False, indent=None),
                encoding="utf-8",
            )
        except Exception:
            logger.warning("job 文件写入失败 %s", job.get("id"))

    def _read_file(self, job_id: str) -> dict[str, Any] | None:
        """从磁盘读取单个 job 文件。非法 job_id 按"查无此 job"处理(同 ModelStore.get
        判例), 挡住穿越读; get_job 路由本就把 None 转成 404, 无需改路由。"""
        try:
            path = self._job_path(job_id)
        except UnsafeEntityId as e:
            logger.warning("拒绝按非法 job_id 读取: %s", e)
            return None
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text("utf-8"))
        except Exception:
            logger.warning("job 文件读取失败 %s", path)
            return None

    def _delete_oldest(self) -> None:
        """删除最老的 job 文件,保持文件数量 < max_jobs。"""
        try:
            files = sorted(self._store_dir.glob("*.json"), key=lambda f: f.stat().st_mtime)
        except Exception:
            return
        while len(files) >= self._max_jobs:
            oldest = files.pop(0)
            try:
                oldest.unlink()
            except Exception:
                logger.warning("旧 job 文件删除失败 %s", oldest)

    def _job_files_sorted(self) -> list[dict[str, Any]]:
        """扫描磁盘上所有 job 文件,按 started_at 从新到旧排序。"""
        jobs: list[dict[str, Any]] = []
        for f in self._store_dir.glob("*.json"):
            try:
                jobs.append(json.loads(f.read_text("utf-8")))
            except Exception:
                continue
        jobs.sort(key=lambda j: j.get("started_at") or "", reverse=True)
        return jobs

    # ===== lifecycle =====

    def create(self, *, task_type: str = "pipeline",
               idempotency_key: str | None = None) -> tuple[str, bool]:
        '创建新任务, 返回 (job_id, reused)'
        with self._lock:
            if self._maintenance:
                raise RuntimeError("系统维护中(数据清理), 请稍后再提交任务")
            aid = self._active_id
            if aid:
                j = self._active_jobs.get(aid)
                if j and j.get("status") in _ACTIVE_STATES:
                    if self._is_orphan_locked(aid):
                        # worker 已死但状态没落地 → 回收为 failed, 放行新任务
                        self._finalize_locked(aid, "failed", error="worker 异常退出(孤儿回收)")
                    else:
                        return aid, True   # 复用活跃任务

            job_id = uuid.uuid4().hex[:10]
            self._active_jobs[job_id] = {
                "id": job_id,
                "type": task_type,
                "idempotency_key": idempotency_key,
                "status": "pending",
                "stage": "init",
                "progress": 0,
                "stage_pct": 0,
                "log": [],
                "started_at": None,
                "finished_at": None,
                "duration_s": None,
                "updated_at": _utc_now(),
                "result": None,
                "error": None,
            }
            self._cancel_events[job_id] = threading.Event()
            self._active_id = job_id
            return job_id, False

    def submit(self, task_type: str, fn: Callable[[TaskContext], Any], *,
               idempotency_key: str | None = None,
               on_finally: Callable[[], None] | None = None) -> tuple[str, bool]:
        '提交一次性后台任务(TaskManager 泛化入口)'
        task_id, reused = self.create(task_type=task_type, idempotency_key=idempotency_key)
        if reused:
            return task_id, True

        ready = threading.Event()   # barrier: future 注册完成前 worker 不执行(消除 attach 竞态)

        def _run() -> None:
            ready.wait(timeout=5)   # 等主线程 attach_future 完成
            try:


                if not self.start(task_id):
                    logger.info("task %s (%s) 启动前已取消/不可启动", task_id, task_type)
                    self.mark_cancelled(task_id)
                    return
                ctx = TaskContext(self, task_id)
                try:
                    result = fn(ctx)
                    self.succeed(task_id, result)   # succeed 内部查取消 → 落 cancelled
                except TaskCancelled:
                    logger.info("task %s (%s) 已取消", task_id, task_type)
                    self.mark_cancelled(task_id)
                except Exception as e:
                    logger.exception("task %s (%s) failed", task_id, task_type)
                    self.fail(task_id, str(e))
            finally:
                if on_finally:
                    try:
                        on_finally()
                    except Exception:
                        logger.exception("task %s on_finally failed", task_id)

        future = _TASK_EXECUTOR.submit(_run)
        self.attach_future(task_id, future)
        ready.set()   # 放行 worker(future 已注册)
        return task_id, False

    # ===== 取消(协作式状态机) =====

    def attach_future(self, job_id: str, future: Any) -> None:
        with self._lock:
            if job_id in self._active_jobs:   # 只给仍活跃任务注册, 防已终态任务留过期 future
                self._futures[job_id] = future

    def is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel_events.get(job_id)
        return bool(ev and ev.is_set())

    def request_cancel(self, job_id: str) -> str:
        """请求取消: 置事件 + 状态转 cancelling。**不立即 fail、不清 active_id** —— 等 worker
        协作退出后由 mark_cancelled 落终态。返回当前状态。"""
        with self._lock:
            j = self._active_jobs.get(job_id)
            if not j or j.get("status") not in ("pending", "running"):
                return j.get("status") if j else "not_found"
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
            j["status"] = "cancelling"
            j["updated_at"] = _utc_now()
            return "cancelling"

    def cancel_active_and_wait(self, timeout: float = TASK_SHUTDOWN_GRACE_S) -> dict:
        '进程关闭前: 给所有活跃任务发协作式取消, 再**有上限地**等它们退出'
        with self._lock:
            ids = [jid for jid, j in self._active_jobs.items()
                   if j.get("status") in _ACTIVE_STATES]
            futures = [fut for jid in ids
                       if (fut := self._futures.get(jid)) is not None]
        for jid in ids:
            self.request_cancel(jid)   # 锁外调用: request_cancel 自己要拿 self._lock
        deadline = time.monotonic() + max(0.0, timeout)
        # ① 先等"活跃表清空" —— kline.py / daily_pipeline._run_tracked 是 create()+自己
        #    起协程/线程跑的, **没有 future 注册**, 只盯 future 会把它们整个漏掉。
        while ids and time.monotonic() < deadline and self.has_active():
            time.sleep(0.05)
        # ② 再等 future 真正退出(worker 的 on_finally 收尾在 mark_cancelled 之后)。
        not_done: set = set()
        if futures:
            _, not_done = _futures_wait(futures,
                                        timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            still = sum(1 for jid in ids if jid in self._active_jobs)
        pending = max(still, len(not_done))
        if pending:
            logger.warning("关闭: %d 个任务未在 %.1fs 宽限期内退出, 不再等待"
                           "(下次启动会标 interrupted)", pending, timeout)
        elif ids:
            logger.info("关闭: %d 个活跃任务已协作退出", len(ids))
        return {"cancelled": len(ids), "pending": pending, "timed_out": bool(pending)}

    def mark_cancelled(self, job_id: str) -> None:
        """worker 确认退出后调用: 落 cancelled 终态。"""
        with self._lock:
            self._finalize_locked(job_id, "cancelled", error="用户取消")

    def _is_orphan_locked(self, job_id: str) -> bool:
        """worker 是否已死但状态仍活跃(同进程内 future 完成却没落终态)。"""
        fut = self._futures.get(job_id)
        return bool(fut is not None and fut.done())

    def start(self, job_id: str) -> bool:
        """原子 pending→running。返回 False = 不可启动(已取消/不存在), worker **不得**
        执行业务函数(评审四轮P1-5: 此前"查取消→start"两步非原子, 间隙取消仍会执行副作用)。"""
        with self._lock:
            j = self._active_jobs.get(job_id)
            if not j:
                return False
            if j["status"] == "cancelling":
                return False   # 已请求取消: 不改回 running, 且调用方不得执行
            j["status"] = "running"
            j["started_at"] = _utc_now()
            # M5: 持久化活跃记录, 供进程重启时孤儿检测(_finalize 会用终态记录覆盖)。
            self._write_file(j)
            return True

    def _finalize_locked(self, job_id: str, status: str, *, result: Any = None,
                         error: str | None = None) -> None:
        """落终态(succeeded/failed/cancelled): 从活跃表移除, 清运行时对象, 写文件。须持锁。"""
        j = self._active_jobs.pop(job_id, None)
        self._cancel_events.pop(job_id, None)
        self._futures.pop(job_id, None)
        if not j:
            return
        j["status"] = status
        j["finished_at"] = _utc_now()
        if status == "succeeded":
            j["progress"] = 100
        j["result"] = result
        j["error"] = error
        j["duration_s"] = _duration_s(j)
        if self._active_id == job_id:
            self._active_id = None
        self._delete_oldest()
        self._write_file(j)

    def succeed(self, job_id: str, result: Any) -> None:
        with self._lock:
            # 若 fn 期间被取消(但没通过 ctx.progress 抛出)→ 落 cancelled 而非 succeeded,
            # 尊重用户取消意图(旧bug: fn未查取消跑完 → 取消被吞, 仍 succeeded)。
            ev = self._cancel_events.get(job_id)
            if ev and ev.is_set():
                self._finalize_locked(job_id, "cancelled", error="用户取消")
            else:
                self._finalize_locked(job_id, "succeeded", result=result)

    def fail(self, job_id: str, error: str) -> None:
        with self._lock:
            self._finalize_locked(job_id, "failed", error=error)

    # ===== progress =====

    def progress(self, job_id: str, stage: str, pct: int, msg: str,
                 stage_pct: int | None = None, skip_log: bool = False) -> None:
        with self._lock:
            j = self._active_jobs.get(job_id)
            if not j:
                return


            stage_changed = j["stage"] != stage
            j["stage"] = stage
            j["updated_at"] = _utc_now()  # 心跳
            j["progress"] = max(0, min(100, int(pct)))
            if stage_pct is not None:
                j["stage_pct"] = max(0, min(100, int(stage_pct)))
            elif stage_changed:
                j["stage_pct"] = 0
            entry = {
                "ts": _utc_now(),
                "stage": stage,
                "msg": msg,
            }
            if skip_log:
                entry["_skip"] = True
            if skip_log and j["log"] and j["log"][-1].get("stage") == stage and j["log"][-1].get("_skip"):
                j["log"][-1] = entry
            else:
                j["log"].append(entry)
                if len(j["log"]) > 200:
                    j["log"] = j["log"][-200:]

    # ===== query =====

    def get(self, job_id: str) -> dict[str, Any] | None:
        # 内存中的活跃 job 优先
        j = self._active_jobs.get(job_id)
        if j:
            return j
        # 否则从磁盘读
        return self._read_file(job_id)

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        # 合并: 内存中的活跃 job + 磁盘文件
        all_jobs: list[dict[str, Any]] = list(self._active_jobs.values())
        all_jobs.extend(self._job_files_sorted())
        # 按 started_at 从新到旧排序,去重(理论上不会有重复)
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for j in sorted(all_jobs, key=lambda x: x.get("started_at") or "", reverse=True):
            jid = j["id"]
            if jid in seen:
                continue
            seen.add(jid)
            result.append(_summary(j))
            if len(result) >= limit:
                break
        return result

    def active_id(self) -> str | None:
        return self._active_id

    def has_active(self) -> bool:
        """是否有 pending/running/cancelling 任务(数据清理等破坏性操作前的护栏)。"""
        with self._lock:
            return bool(self._active_jobs)

    @contextmanager
    def maintenance(self):
        '维护模式(评审五轮P1-4): 检查活跃任务与拒绝新任务在**同一临界区**——'
        with self._lock:
            if self._active_jobs:
                raise RuntimeError("有同步/回测任务正在运行, 请先取消或等其结束")
            self._maintenance = True
        try:
            yield
        finally:
            with self._lock:
                self._maintenance = False

    def clear(self) -> None:
        """清空所有任务（内存 + 磁盘文件）。"""
        with self._lock:
            self._active_jobs.clear()
            self._cancel_events.clear()
            self._futures.clear()
            self._active_id = None
            for f in self._store_dir.glob("*.json"):
                try:
                    f.unlink()
                except Exception:
                    pass


class TaskContext:
    """传给任务 fn 的上下文: 报进度(内含取消检查)+ 查取消。取代散落的
    job_store.progress(job_id, ...) 直调, 业务代码不再持有 store+job_id 两个引用。"""

    def __init__(self, manager: JobStore, task_id: str) -> None:
        self._mgr = manager
        self.task_id = task_id

    def progress(self, stage: str, pct: int, msg: str, *,
                 stage_pct: int | None = None, skip_log: bool = False) -> None:
        if self._mgr.is_cancelled(self.task_id):
            raise TaskCancelled()
        self._mgr.progress(self.task_id, stage, pct, msg, stage_pct=stage_pct, skip_log=skip_log)

    def cancelled(self) -> bool:
        return self._mgr.is_cancelled(self.task_id)


def _summary(j: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": j["id"],
        "type": j.get("type", "pipeline"),
        "status": j["status"],
        "stage": j["stage"],
        "progress": j["progress"],
        "stage_pct": j.get("stage_pct", 0),


        "started_at": normalize_ts(j["started_at"]),
        "finished_at": normalize_ts(j["finished_at"]),
        "updated_at": normalize_ts(j.get("updated_at")),
        "duration_s": j["duration_s"],
        "result": j["result"],
        "error": j["error"],
    }


def _duration_s(j: dict[str, Any]) -> float | None:
    if not j.get("started_at") or not j.get("finished_at"):
        return None
    try:
        s = datetime.fromisoformat(j["started_at"])
        e = datetime.fromisoformat(j["finished_at"])
        return round((e - s).total_seconds(), 2)
    except Exception:
        return None


# 进程内单例
job_store = JobStore()

# TaskManager 泛化(M1)别名: 新代码用 TaskManager/task_manager 语义, 旧代码(pipeline/kline)
# 继续用 JobStore/job_store —— 同一实例, 零行为变化。规范导入见 app/services/task_manager.py。
TaskManager = JobStore
task_manager = job_store


def shutdown_tasks(timeout: float = TASK_SHUTDOWN_GRACE_S) -> dict:
    '组合根(lifespan)的关闭钩子: **先取消 + 有限等待, 再关线程池**'
    res = job_store.cancel_active_and_wait(timeout)
    _TASK_EXECUTOR.shutdown(wait=False, cancel_futures=True)
    return res
