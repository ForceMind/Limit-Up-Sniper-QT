'成交取证流水'
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from threading import Lock

logger = logging.getLogger(__name__)

_LOCK = Lock()
_KEEP_LINES = 20000      # 每文件保留的最近条数(约合数月成交, 超出从头截断)


def _path(data_dir) -> Path:
    return Path(data_dir) / "trade_forensics.jsonl"


def record(data_dir, model_id: str, action_id: str, rec: dict) -> None:
    '追加一条成交取证'
    try:
        line = {"ts": datetime.now().isoformat(timespec="seconds"),
                "model_id": model_id, "action_id": action_id, **rec}
        p = _path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        logger.warning("成交取证落盘失败(不阻断交易): %s", e)


def read_recent(data_dir, *, limit: int = 200, model_id: str = "",
                code: str = "") -> list[dict]:
    """按写入序倒序读最近的取证记录(供审计/远程只读任务)。"""
    p = _path(data_dir)
    if not p.exists():
        return []
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        logger.warning("成交取证读取失败: %s", e)
        return []
    out: list[dict] = []
    for ln in reversed(lines[-_KEEP_LINES:]):
        ln = ln.strip()
        if not ln:
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            continue          # 单条坏行不该拖垮整份读取
        if model_id and r.get("model_id") != model_id:
            continue
        if code and r.get("code") != code:
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out
