'盘中增强特征快照读取(Step 1 服务端)'
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SNAP: dict[str, Any] | None = None
_SNAP_MTIME: float = 0.0
_SNAP_PATH: str = ""


def _snapshot_path(data_dir) -> Path:
    return Path(data_dir) / "intraday_enriched_snapshot.json"


def load_enriched_snapshot(data_dir) -> dict[str, Any]:
    """加载快照(mtime 缓存, 单 worker 安全)。返回 {"date": .., "features": {code: {...}}}。缺失=空。"""
    global _SNAP, _SNAP_MTIME, _SNAP_PATH
    p = _snapshot_path(data_dir)
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        _SNAP = {"date": "", "features": {}}
        return _SNAP
    if _SNAP is None or str(p) != _SNAP_PATH or mtime != _SNAP_MTIME:
        try:
            with open(p, encoding="utf-8") as f:
                _SNAP = json.load(f)
            _SNAP_MTIME, _SNAP_PATH = mtime, str(p)
            logger.info("盘中增强快照加载: date=%s 股票数=%d",
                        _SNAP.get("date"), len(_SNAP.get("features", {})))
        except (OSError, ValueError) as e:
            logger.warning("盘中增强快照加载失败(fail-open): %s", e)
            _SNAP = {"date": "", "features": {}}
    return _SNAP


def get_enriched(data_dir, code: str) -> dict[str, Any]:
    """取某股 D-1 增强特征。不在快照=空 dict(模型按缺失处理)。"""
    snap = load_enriched_snapshot(data_dir)
    return snap.get("features", {}).get(code, {})


def snapshot_date(data_dir) -> str:
    return load_enriched_snapshot(data_dir).get("date", "")
