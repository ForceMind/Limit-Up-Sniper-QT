from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

# guard 契约: (new_obj, existing_path) -> None 放行 / str 拒绝理由
Guard = Callable[[Any, Path], str | None]


def manifest_path(path) -> Path:
    '产物 → 其 manifest 路径'
    p = Path(path)
    return p.with_suffix(p.suffix + ".manifest.json")


def read_manifest(path) -> dict:
    """读产物的 manifest(不存在/损坏 → {})。"""
    mf = manifest_path(path)
    if not mf.exists():
        return {}
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("manifest 损坏 %s: %s", mf.name, str(e)[:80])
        return {}


def _write_manifest(path: Path, extra: dict, rows: int | None) -> str:
    gid = uuid4().hex
    mf = manifest_path(path)
    payload = {"generation_id": gid, "target": path.name,
               "published_at": datetime.now().isoformat(timespec="seconds"), **extra}
    if rows is not None:
        payload["rows"] = rows
    tmp = mf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(mf)
    return gid


def publish_parquet(path, df, *, guard: Guard | None = None,
                    manifest: dict | None = None) -> dict:
    """原子发布 parquet(可选 guard 校验 + manifest 伴生)。返回 {status, ...}。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if guard is not None:
        why = guard(df, p)
        if why:
            logger.warning("拒绝发布 %s: %s", p.name, why)
            return {"status": "refused", "reason": why}
    tmp = p.with_suffix(p.suffix + ".tmp")
    df.write_parquet(tmp)
    tmp.replace(p)
    out = {"status": "ok", "rows": int(getattr(df, "height", 0) or 0)}
    if manifest is not None:
        out["generation_id"] = _write_manifest(p, manifest, out["rows"])
    return out


def publish_json(path, obj, *, guard: Guard | None = None,
                 manifest: dict | None = None) -> dict:
    """原子发布 JSON(可选 guard + manifest)。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if guard is not None:
        why = guard(obj, p)
        if why:
            logger.warning("拒绝发布 %s: %s", p.name, why)
            return {"status": "refused", "reason": why}
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    out = {"status": "ok"}
    if manifest is not None:
        out["generation_id"] = _write_manifest(p, manifest, None)
    return out


# ---------------- 常用 guard(把踩过的坑做成可复用规则) ----------------

def not_smaller_than(ratio: float) -> Guard:

    def _g(df, existing: Path) -> str | None:
        if not existing.exists():
            return None
        try:
            import polars as pl
            old = pl.scan_parquet(existing).select(pl.len()).collect().item()
        except Exception:
            return None      # 旧文件不可读=不阻拦新的
        new_h = int(getattr(df, "height", 0) or 0)
        if new_h < old * ratio:
            return f"新{new_h}行 < 旧{old}×{ratio:.0%}"
        return None
    return _g


def non_empty_list(field: str) -> Guard:

    def _g(obj, existing: Path) -> str | None:
        if not existing.exists():
            return None
        if isinstance(obj, dict) and not (obj.get(field) or []):
            return f"{field} 为空, 保留现有产物"
        return None
    return _g
