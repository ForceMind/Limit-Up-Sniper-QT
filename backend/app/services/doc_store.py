from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


class DocConflict(RuntimeError):
    """乐观锁冲突: 读出来之后有别人改过。调用方应重读重放, 不许覆盖。"""


def backend() -> str:
    """当前后端。`json`(默认, 现状) 或 `sqlite`。"""
    return (os.environ.get("DOC_STORE_BACKEND") or "json").strip().lower()


# ---------------------------------------------------------------------------
# SQLite 后端
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS json_docs (
    ns TEXT NOT NULL,                -- 'paper_account' | 'quant_model' | 'preferences' | ...
    key TEXT NOT NULL,               -- account_id / model_id
    payload TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (ns, key)
);
"""


def _conn(data_dir):
    from app.services.control_store import exec_schema_with_retry, get_conn
    c = get_conn(data_dir)
    if c is None:
        return None
    if not exec_schema_with_retry(c, _SCHEMA, "json_docs"):
        return None
    return c


def sqlite_load(data_dir, ns: str, key: str) -> tuple[dict | None, int]:
    """读一份文档, 返回 (payload, rev)。不存在返回 (None, 0)。"""
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        raise OSError("control.sqlite3 不可用, 拒绝回退默认值(防凭空印钱)")
    with _lock:
        row = c.execute("SELECT payload, rev FROM json_docs WHERE ns=? AND key=?",
                        (ns, key)).fetchone()
    if not row:
        return None, 0
    try:
        return json.loads(row[0]), int(row[1])
    except Exception as e:
        # 与 JSON 后端同款语义: 真损坏不静默清零, 如实上抛由调用方决定
        raise ValueError(f"json_docs 内容损坏 ns={ns} key={key}: {e}") from e


def sqlite_save(data_dir, ns: str, key: str, payload: dict, rev: int) -> int:
    """写一份文档(要求 rev 未变), 返回新 rev。冲突抛 DocConflict。"""
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        raise OSError("control.sqlite3 不可用, 写入失败")
    blob = json.dumps(payload, ensure_ascii=False)
    with _lock:
        try:
            c.execute("BEGIN IMMEDIATE")
        except Exception:
            pass
        try:
            if rev == 0:
                try:
                    c.execute(
                        "INSERT INTO json_docs(ns, key, payload, rev, updated_at)"
                        " VALUES(?,?,?,1,datetime('now'))", (ns, key, blob))
                    c.commit()
                    return 1
                except Exception:
                    c.rollback()
                    raise DocConflict(f"{ns}/{key} 已存在(并发创建)") from None
            cur = c.execute(
                "UPDATE json_docs SET payload=?, rev=rev+1, updated_at=datetime('now')"
                " WHERE ns=? AND key=? AND rev=?", (blob, ns, key, rev))
            if cur.rowcount != 1:
                c.rollback()
                raise DocConflict(f"{ns}/{key} 版本冲突(期望 rev={rev})")
            c.commit()
            return rev + 1
        except DocConflict:
            raise
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def sqlite_exists(data_dir, ns: str, key: str) -> bool:
    '某份文档是否存在'
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        raise OSError("control.sqlite3 不可用, 拒绝把'查不到'当成'不存在'")
    with _lock:
        row = c.execute("SELECT 1 FROM json_docs WHERE ns=? AND key=? LIMIT 1",
                        (ns, key)).fetchone()
    return row is not None


def sqlite_delete(data_dir, ns: str, key: str) -> bool:
    '删一份文档, 返回是否真的删掉了一行(本来就不存在 → False, 不报错)'
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        raise OSError("control.sqlite3 不可用, 删除失败")
    with _lock:
        try:
            c.execute("BEGIN IMMEDIATE")
        except Exception:
            pass
        try:
            cur = c.execute("DELETE FROM json_docs WHERE ns=? AND key=?", (ns, key))
            c.commit()
            return cur.rowcount > 0
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def sqlite_keys(data_dir, ns: str) -> list[str]:
    """列出某个命名空间下全部 key(取代 `glob('*.json')` 逐个读)。"""
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        return []
    with _lock:
        rows = c.execute("SELECT key FROM json_docs WHERE ns=? ORDER BY key",
                         (ns,)).fetchall()
    return [r[0] for r in rows]


def sqlite_load_all(data_dir, ns: str) -> dict[str, dict]:
    '一次读回整个命名空间 {key: payload}(治"100 个模型 = 100 次文件读")'
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        return {}
    with _lock:
        rows = c.execute("SELECT key, payload FROM json_docs WHERE ns=? ORDER BY key",
                         (ns,)).fetchall()
    out = {}
    for k, blob in rows:
        try:
            out[k] = json.loads(blob)
        except Exception:
            logger.warning("json_docs 跳过损坏文档 ns=%s key=%s", ns, k)
    return out


def sqlite_load_all_with_rev(data_dir, ns: str) -> dict[str, tuple[dict, int]]:
    '一次读回整个命名空间 {key: (payload, rev)}'
    from app.services.control_store import _lock
    c = _conn(data_dir)
    if c is None:
        return {}
    with _lock:
        rows = c.execute("SELECT key, payload, rev FROM json_docs WHERE ns=? ORDER BY key",
                         (ns,)).fetchall()
    out = {}
    for k, blob, rev in rows:
        try:
            out[k] = (json.loads(blob), int(rev))
        except Exception:
            logger.warning("json_docs 跳过损坏文档 ns=%s key=%s", ns, k)
    return out


# ---------------------------------------------------------------------------
# 迁移(一次性, 幂等)
# ---------------------------------------------------------------------------

def migrate_dir(data_dir, ns: str, src_dir: Path, *, pattern: str = "*.json",
                key_of=None, rename_migrated: bool = False) -> dict:
    '把一个目录下的 JSON 文件搬进 json_docs'
    src_dir = Path(src_dir)
    out = {"ns": ns, "scanned": 0, "migrated": 0, "skipped_existing": 0, "failed": []}
    if not src_dir.is_dir():
        return out
    existing = set(sqlite_keys(data_dir, ns))
    for p in sorted(src_dir.glob(pattern)):
        out["scanned"] += 1
        key = key_of(p) if key_of else p.stem
        if key in existing:
            out["skipped_existing"] += 1
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            sqlite_save(data_dir, ns, key, payload, 0)
            out["migrated"] += 1
            if rename_migrated:
                p.replace(p.with_suffix(p.suffix + ".migrated"))
        except Exception as e:
            out["failed"].append(f"{p.name}: {str(e)[:80]}")
    return out


def verify_dir(data_dir, ns: str, src_dir: Path, *, pattern: str = "*.json",
               key_of=None) -> dict:
    """迁移后对拍: 逐个文件与库里的内容深比较。**不等就如实报, 不修。**"""
    src_dir = Path(src_dir)
    out = {"ns": ns, "compared": 0, "equal": 0, "mismatch": [], "missing": []}
    if not src_dir.is_dir():
        return out
    for p in sorted(src_dir.glob(pattern)):
        key = key_of(p) if key_of else p.stem
        out["compared"] += 1
        try:
            src = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            out["mismatch"].append(f"{key}: 源文件读失败 {str(e)[:60]}")
            continue
        got, _rev = sqlite_load(data_dir, ns, key)
        if got is None:
            out["missing"].append(key)
        elif got == src:
            out["equal"] += 1
        else:
            out["mismatch"].append(key)
    return out
