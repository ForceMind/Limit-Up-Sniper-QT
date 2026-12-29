from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from contextlib import contextmanager

from app.services.control_store import (
    GLOBAL_SINGLE_ACTIVE,
    SLOT_HEARTBEAT_SECONDS,  # noqa: F401
    SLOT_STALE_SECONDS,
    _lock,
    get_conn,
)

logger = logging.getLogger(__name__)


class JobFinishError(RuntimeError):
    '终态写库在**数据库层面**失败(连不上 / 写不进去)'


def self_holder(role: str = "", task_id: str = "") -> str:
    """本进程的持有者标识: '<role>:<pid>:<task_id>'(诊断用, 能一眼看出谁占着)。"""
    return f"{role or os.environ.get('APP_ROLE', 'all')}:{os.getpid()}:{task_id}"


@contextmanager
def _tx(data_dir, *, immediate: bool = True):
    '写事务'
    c = get_conn(data_dir)
    if c is None:
        yield None
        return
    with _lock:
        try:
            c.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        except sqlite3.OperationalError:
            pass          # 已在事务里(共享连接的隐式事务), 直接沿用
        try:
            yield c
            c.commit()
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


# ---------------------------------------------------------------------------
# 互斥槽(跨进程"全局单活跃")
# ---------------------------------------------------------------------------

def acquire_slot(data_dir, slot: str, holder: str,
                 stale_seconds: float = SLOT_STALE_SECONDS) -> bool:
    '抢一个互斥槽'
    try:
        with _tx(data_dir) as c:
            if c is None:
                return False          # fail-closed: 拿不到库就是没拿到槽
            try:
                c.execute(
                    "INSERT INTO task_slots(slot, holder, acquired_at, heartbeat_at)"
                    " VALUES(?,?,datetime('now'),datetime('now'))", (slot, holder))
                return True
            except sqlite3.IntegrityError:
                pass                  # 槽已存在 → 看能不能因心跳过期而接管
            cur = c.execute(
                "UPDATE task_slots SET holder=?, acquired_at=datetime('now'),"
                " heartbeat_at=datetime('now')"
                " WHERE slot=? AND heartbeat_at < datetime('now', ?)",
                (holder, slot, f"-{int(stale_seconds)} seconds"))
            took = cur.rowcount == 1
            if took:
                logger.warning("接管过期任务槽 %s(原持有方心跳超过 %ss 未更新)",
                               slot, int(stale_seconds))
            return took
    except Exception as e:
        logger.warning("acquire_slot(%s) 失败, 按未拿到处理: %s", slot, e)
        return False


def heartbeat_slot(data_dir, slot: str, holder: str) -> bool:
    '持有期间定期调(建议 SLOT_HEARTBEAT_SECONDS)'
    try:
        with _tx(data_dir) as c:
            if c is None:
                return False
            cur = c.execute(
                "UPDATE task_slots SET heartbeat_at=datetime('now')"
                " WHERE slot=? AND holder=?", (slot, holder))
            return cur.rowcount == 1
    except Exception as e:
        logger.warning("heartbeat_slot(%s) 失败: %s", slot, e)
        return False


def release_slot(data_dir, slot: str, holder: str) -> bool:
    """释放槽。只有持有者能释放(防止 B 把 A 的槽误删)。"""
    try:
        with _tx(data_dir) as c:
            if c is None:
                return False
            cur = c.execute("DELETE FROM task_slots WHERE slot=? AND holder=?",
                            (slot, holder))
            return cur.rowcount == 1
    except Exception as e:
        logger.warning("release_slot(%s) 失败: %s", slot, e)
        return False


def slot_state(data_dir, slot: str) -> dict | None:
    """槽的当前状态(诊断/状态接口用)。空槽返回 None。"""
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            row = c.execute(
                "SELECT holder, acquired_at, heartbeat_at,"
                " CAST((julianday('now')-julianday(heartbeat_at))*86400 AS INTEGER)"
                " FROM task_slots WHERE slot=?", (slot,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    return {"slot": slot, "holder": row[0], "acquired_at": row[1],
            "heartbeat_at": row[2], "heartbeat_age_s": row[3],
            "stale": (row[3] or 0) > SLOT_STALE_SECONDS}


@contextmanager
def single_active(data_dir, holder: str, slot: str = GLOBAL_SINGLE_ACTIVE):
    '便捷用法: `with single_active(dd, h) as got:`'
    got = acquire_slot(data_dir, slot, holder)
    try:
        yield got
    finally:
        if got:
            release_slot(data_dir, slot, holder)


# ---------------------------------------------------------------------------
# 任务队列(api 提交 → worker 认领)
# ---------------------------------------------------------------------------

def submit_job(data_dir, job_type: str, params: dict | None = None) -> str | None:
    """提交一个待执行任务, 返回 job_id。库不可用返回 None(调用方须如实报错)。"""
    jid = uuid.uuid4().hex[:16]
    try:
        with _tx(data_dir) as c:
            if c is None:
                return None
            c.execute(
                "INSERT INTO submitted_jobs(id, type, params, status, submitted_at)"
                " VALUES(?,?,?,'pending',datetime('now'))",
                (jid, job_type, json.dumps(params or {}, ensure_ascii=False)))
        return jid
    except Exception as e:
        logger.warning("submit_job(%s) 失败: %s", job_type, e)
        return None


def claim_job(data_dir, holder: str, types: list[str] | None = None) -> dict | None:
    'worker 侧: 认领最早的一个 pending 任务'
    try:
        with _tx(data_dir) as c:
            if c is None:
                return None
            if types:
                ph = ",".join("?" * len(types))
                row = c.execute(
                    f"SELECT id, type, params FROM submitted_jobs"
                    f" WHERE status='pending' AND type IN ({ph})"
                    f" ORDER BY submitted_at LIMIT 1", list(types)).fetchone()
            else:
                row = c.execute(
                    "SELECT id, type, params FROM submitted_jobs"
                    " WHERE status='pending' ORDER BY submitted_at LIMIT 1").fetchone()
            if not row:
                return None
            cur = c.execute(
                "UPDATE submitted_jobs SET status='running', holder=?,"
                " started_at=datetime('now')"
                " WHERE id=? AND status='pending'", (holder, row[0]))
            if cur.rowcount != 1:
                return None       # 被别人抢先 —— 正常竞争, 不是错误
            try:
                params = json.loads(row[2])
            except Exception:
                params = {}
            return {"id": row[0], "type": row[1], "params": params}
    except Exception as e:
        logger.warning("claim_job 失败: %s", e)
        return None


def finish_job(data_dir, job_id: str, *, result: dict | None = None,
               error: str = "") -> bool:
    '标记任务终态'
    status = "failed" if error else "done"
    try:
        with _tx(data_dir) as c:
            if c is None:
                raise JobFinishError(
                    f"control.sqlite3 不可用, 任务 {job_id} 的终态未落库")
            cur = c.execute(
                "UPDATE submitted_jobs SET status=?, finished_at=datetime('now'),"
                " result=?, error=? WHERE id=? AND status='running'",
                (status, json.dumps(result or {}, ensure_ascii=False),
                 error[:500], job_id))
            return cur.rowcount == 1
    except JobFinishError:
        raise
    except Exception as e:
        logger.error("finish_job(%s) 写库失败, 终态未落地: %s", job_id, e)
        raise JobFinishError(f"任务 {job_id} 终态写库失败: {e}") from e


def get_job(data_dir, job_id: str) -> dict | None:
    c = get_conn(data_dir)
    if c is None:
        return None
    try:
        with _lock:
            row = c.execute(
                "SELECT id, type, params, status, holder, submitted_at, started_at,"
                " finished_at, result, error FROM submitted_jobs WHERE id=?",
                (job_id,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    def _j(s):
        try:
            return json.loads(s) if s else {}
        except Exception:
            return {}
    return {"id": row[0], "type": row[1], "params": _j(row[2]), "status": row[3],
            "holder": row[4], "submitted_at": row[5], "started_at": row[6],
            "finished_at": row[7], "result": _j(row[8]), "error": row[9] or ""}


def list_jobs(data_dir, status: str = "", limit: int = 50) -> list[dict]:
    c = get_conn(data_dir)
    if c is None:
        return []
    sql = ("SELECT id, type, status, holder, submitted_at, started_at, finished_at"
           " FROM submitted_jobs")
    params: list = []
    if status:
        sql += " WHERE status=?"
        params.append(status)
    sql += " ORDER BY submitted_at DESC LIMIT ?"
    params.append(int(limit))
    try:
        with _lock:
            rows = c.execute(sql, params).fetchall()
    except Exception:
        return []
    return [{"id": r[0], "type": r[1], "status": r[2], "holder": r[3],
             "submitted_at": r[4], "started_at": r[5], "finished_at": r[6]}
            for r in rows]


def reap_stale_jobs(data_dir, stale_seconds: float = 3600.0) -> int:
    '把"跑了很久却没有终态"的任务标 **failed**, 返回处理条数'
    try:
        with _tx(data_dir) as c:
            if c is None:
                return 0
            cur = c.execute(
                "UPDATE submitted_jobs SET status='failed',"
                " finished_at=datetime('now'),"
                " error='超过 " + str(int(stale_seconds)) + "s 无终态(执行进程可能已退出),"
                " 未自动重排以免双执行'"
                " WHERE status='running' AND started_at < datetime('now', ?)",
                (f"-{int(stale_seconds)} seconds",))
            return cur.rowcount
    except Exception as e:
        logger.warning("reap_stale_jobs 失败: %s", e)
        return 0
