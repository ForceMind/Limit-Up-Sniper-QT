from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.services.safe_ids import UnsafeEntityId, safe_entity_file

logger = logging.getLogger(__name__)

_lock = threading.Lock()


def _dir(data_dir) -> Path:
    p = Path(data_dir) / "evolution_runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _path(data_dir, run_id: str) -> Path:
    'run_id → run 文件路径'
    return safe_entity_file(_dir(data_dir), run_id, entity_name="run_id")


def create_run(data_dir, params: dict) -> str:
    run_id = "run_" + uuid.uuid4().hex[:8]
    _write(data_dir, run_id, {
        "run_id": run_id, "status": "running",
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "params": params, "generations_curve": [], "result": None,
    })
    return run_id


def _write(data_dir, run_id, data) -> None:
    with _lock:
        _path(data_dir, run_id).write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def read_run(data_dir, run_id) -> dict | None:
    # 非法 run_id 按"查无此 run"处理(同 ModelStore.get 判例), 挡住穿越读; 前端轮询
    # 页面本就把 None/404 当"还没有这条记录"展示, 无需改路由。
    try:
        p = _path(data_dir, run_id)
    except UnsafeEntityId as e:
        logger.warning("拒绝按非法 run_id 读取: %s", e)
        return None
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def update_progress(data_dir, run_id, gen_info: dict) -> None:
    d = read_run(data_dir, run_id)
    if not d:
        return
    d["generations_curve"].append({**gen_info, "ts": time.time()})
    _write(data_dir, run_id, d)


def finish_run(data_dir, run_id, result: dict | None, error: str = "") -> None:
    d = read_run(data_dir, run_id) or {"run_id": run_id, "generations_curve": []}
    d["status"] = "failed" if error else "done"
    d["error"] = error
    d["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    if result:
        d["result"] = {"summary": result.get("summary", {}),
                       "created": [{"id": m.get("id"), "name": m.get("name"),
                                    "sharpe": (m.get("metrics") or {}).get("sharpe")}
                                   for m in result.get("created", [])]}
    _write(data_dir, run_id, d)


def list_runs(data_dir, limit: int = 30) -> list[dict]:
    runs = []
    for p in sorted(_dir(data_dir).glob("run_*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            runs.append({"run_id": d.get("run_id"), "status": d.get("status"),
                         "started_at": d.get("started_at"), "finished_at": d.get("finished_at", ""),
                         "params": d.get("params", {}),
                         "best_sharpe": (d.get("generations_curve") or [{}])[-1].get("best_sharpe"),
                         "gens_done": len(d.get("generations_curve") or [])})
        except Exception:
            continue
    return runs
