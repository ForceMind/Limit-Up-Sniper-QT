'告警触发记录存储 — JSONL 追加写 + 滚动清理'
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# 保留策略
MAX_DAYS = 7
MAX_RECORDS = 5000
# 每隔多少次写入触发一次清理 (避免每次写都 prune)
PRUNE_EVERY = 20

_lock = threading.Lock()
_write_count = 0


_TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    ts INTEGER NOT NULL,             -- 毫秒时间戳(与 JSONL 口径一致)
    source TEXT, type TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alerts_ts ON alerts(ts DESC);
"""


def _backend() -> str:
    from app.services.doc_store import backend
    return backend()


def _conn(data_dir):
    from app.services.control_store import exec_schema_with_retry, get_conn
    c = get_conn(data_dir)
    if c is None:
        return None
    if not exec_schema_with_retry(c, _TABLE_SCHEMA, "alerts"):
        return None
    return c


def _sql_append(data_dir, events: list[dict]) -> bool:
    """写 SQLite。返回是否写成 —— 写不成由调用方回落 JSONL(告警不能丢)。"""
    from app.services.control_store import _lock as _clock
    c = _conn(data_dir)
    if c is None:
        return False
    rows = [(int(e.get("ts", 0) or 0), str(e.get("source") or ""),
             str(e.get("type") or ""), json.dumps(e, ensure_ascii=False))
            for e in events]
    try:
        with _clock:
            c.executemany(
                "INSERT INTO alerts(ts, source, type, payload) VALUES(?,?,?,?)", rows)
            # 保留策略与 JSONL 一致: 近 MAX_DAYS 天 且 至多 MAX_RECORDS 条
            import time as _t
            cutoff = int((_t.time() - MAX_DAYS * 86400) * 1000)
            c.execute("DELETE FROM alerts WHERE ts < ?", (cutoff,))
            c.execute("DELETE FROM alerts WHERE rowid NOT IN"
                      " (SELECT rowid FROM alerts ORDER BY ts DESC LIMIT ?)",
                      (MAX_RECORDS,))
            c.commit()
        return True
    except Exception as e:
        logger.warning("alerts 写 SQLite 失败, 回落 JSONL: %s", e)
        return False


def _sql_count(data_dir) -> int | None:
    """库不可用返回 None → 调用方回落 JSONL(与 `_sql_list` 同款语义)。"""
    from app.services.control_store import _lock as _clock
    c = _conn(data_dir)
    if c is None:
        return None
    try:
        with _clock:
            row = c.execute("SELECT COUNT(*) FROM alerts").fetchone()
    except Exception as e:
        logger.warning("alerts 计数失败, 回落 JSONL: %s", e)
        return None
    return int(row[0]) if row else 0


def _sql_clear(data_dir) -> int | None:
    """清空并返回清除前的条数。库不可用返回 None → 调用方回落 JSONL。"""
    from app.services.control_store import _lock as _clock
    c = _conn(data_dir)
    if c is None:
        return None
    try:
        with _clock:
            n = c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
            c.execute("DELETE FROM alerts")
            c.commit()
    except Exception as e:
        logger.warning("alerts 清空失败, 回落 JSONL: %s", e)
        return None
    return int(n)


def _sql_delete_one(data_dir, ts: int) -> bool | None:
    """按 ts 删第一条(rowid 最小的那条, 对应 JSONL 版"先写的算第一条")。
    库不可用返回 None → 调用方回落 JSONL; 没找到该 ts 返回 False。"""
    from app.services.control_store import _lock as _clock
    c = _conn(data_dir)
    if c is None:
        return None
    try:
        with _clock:
            row = c.execute(
                "SELECT rowid FROM alerts WHERE ts=? ORDER BY rowid LIMIT 1",
                (ts,)).fetchone()
            if row is None:
                return False
            c.execute("DELETE FROM alerts WHERE rowid=?", (row[0],))
            c.commit()
        return True
    except Exception as e:
        logger.warning("alerts 删除失败, 回落 JSONL: %s", e)
        return None


def _sql_list(data_dir, days: int, limit: int, source, type_) -> list[dict] | None:
    """带索引的查询(不再全量加载)。库不可用返回 None → 调用方走 JSONL。"""
    import time as _t

    from app.services.control_store import _lock as _clock
    c = _conn(data_dir)
    if c is None:
        return None
    sql = "SELECT payload FROM alerts WHERE ts >= ?"
    params: list = [int((_t.time() - days * 86400) * 1000)]
    if source:
        sql += " AND source = ?"; params.append(source)
    if type_:
        sql += " AND type = ?"; params.append(type_)
    sql += " ORDER BY ts DESC LIMIT ?"
    params.append(int(limit))
    try:
        with _clock:
            rows = c.execute(sql, params).fetchall()
    except Exception as e:
        logger.warning("alerts 查询失败, 回落 JSONL: %s", e)
        return None
    out = []
    for (blob,) in rows:
        try:
            out.append(json.loads(blob))
        except Exception:
            continue
    return out


def _path(data_dir: Path) -> Path:
    p = data_dir / "user_data" / "alerts.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def append(data_dir: Path, event: dict) -> None:
    """追加一条触发记录。event 应含 ts(毫秒)、rule_id、source 等字段。"""
    if _backend() == "sqlite":
        # 复用批量路径, 避免单条/批量两处逻辑各写一遍后漂移
        return append_many(data_dir, [event])
    line = json.dumps(event, ensure_ascii=False)
    with _lock:
        p = _path(data_dir)
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        global _write_count
        _write_count += 1
        if _write_count >= PRUNE_EVERY:
            _write_count = 0
            _prune_locked(p)


def append_many(data_dir: Path, events: list[dict]) -> None:
    """批量追加。"""
    if not events:
        return
    # sqlite 后端优先; 写不成**回落 JSONL 而不是丢** —— 告警丢了用户就永远
    # 看不到那次触发, 比多写一份重要得多(与账本的 fail-closed 取舍不同:
    # 那边宁可失败也不能记错账, 这边宁可多留一份也不能没有)。
    if _backend() == "sqlite" and _sql_append(data_dir, events):
        return
    with _lock:
        p = _path(data_dir)
        with p.open("a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        global _write_count
        _write_count += len(events)
        if _write_count >= PRUNE_EVERY:
            _write_count = 0
            _prune_locked(p)


def list_recent(
    data_dir: Path,
    days: int = MAX_DAYS,
    limit: int = MAX_RECORDS,
    source: str | None = None,
    type: str | None = None,
) -> list[dict]:
    """读取近 N 天记录,按时间倒序,支持按 source/type 过滤。

    sqlite 后端走带索引的 WHERE+ORDER BY+LIMIT, 不再"全量加载到内存过滤"。
    """
    if _backend() == "sqlite":
        got = _sql_list(data_dir, days, limit, source, type)
        if got is not None:
            return got
    import time
    cutoff = (time.time() - days * 86400) * 1000  # 毫秒
    out: list[dict] = []
    p = _path(data_dir)
    if not p.exists():
        return []
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("ts", 0) < cutoff:
                    continue
                if source and ev.get("source") != source:
                    continue
                if type and ev.get("type") != type:
                    continue
                out.append(ev)
    except Exception as e:
        logger.warning("alert_store 读取失败: %s", e)
        return []
    # 时间倒序 + 截断
    out.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return out[:limit]


def clear(data_dir: Path) -> int:
    """清空全部记录,返回清除的条数。"""
    if _backend() == "sqlite":
        got = _sql_clear(data_dir)
        if got is not None:
            return got
    with _lock:
        p = _path(data_dir)
        if not p.exists():
            return 0
        count = 0
        try:
            with p.open("r", encoding="utf-8") as f:
                count = sum(1 for line in f if line.strip())
        except Exception:
            pass
        p.write_text("", encoding="utf-8")
        return count


def delete_one(data_dir: Path, ts: int) -> bool:
    """删除指定 ts 的单条记录,返回是否删除成功。

    JSONL 无主键, 用 ts(毫秒时间戳) 作为标识。
    若存在多条同 ts, 只删第一条。
    """
    if _backend() == "sqlite":
        got = _sql_delete_one(data_dir, ts)
        if got is not None:
            return got
    with _lock:
        p = _path(data_dir)
        if not p.exists():
            return False
        kept: list[dict] = []
        deleted = False
        try:
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if not deleted and ev.get("ts") == ts:
                        deleted = True
                        continue
                    kept.append(ev)
        except Exception as e:
            logger.warning("alert_store delete_one 读取失败: %s", e)
            return False
        if not deleted:
            return False
        try:
            with p.open("w", encoding="utf-8") as f:
                for ev in kept:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning("alert_store delete_one 写入失败: %s", e)
            return False
        return True


def count(data_dir: Path) -> int:
    """返回当前记录总数。"""
    if _backend() == "sqlite":
        got = _sql_count(data_dir)
        if got is not None:
            return got
    p = _path(data_dir)
    if not p.exists():
        return 0
    try:
        with p.open("r", encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0


def _prune_locked(p: Path) -> None:
    """(调用方需持锁) 保留近 MAX_DAYS 天 + 上限 MAX_RECORDS 条。"""
    import time
    cutoff = (time.time() - MAX_DAYS * 86400) * 1000
    kept: list[dict] = []
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("ts", 0) >= cutoff:
                    kept.append(ev)
    except FileNotFoundError:
        return
    except Exception as e:
        logger.warning("alert_store prune 读取失败: %s", e)
        return
    # 上限截断 (保留最新的)
    if len(kept) > MAX_RECORDS:
        kept.sort(key=lambda x: x.get("ts", 0))
        kept = kept[-MAX_RECORDS:]
    # 重写文件
    try:
        with p.open("w", encoding="utf-8") as f:
            for ev in kept:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning("alert_store prune 写入失败: %s", e)
