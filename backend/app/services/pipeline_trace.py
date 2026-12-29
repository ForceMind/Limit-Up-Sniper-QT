'手动触发盘后管道的阶段轨迹(落盘, 重启后还在)'

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

FILE = "pipeline_stage_trace.jsonl"
SAME_STAGE_EVERY_S = 30.0
KEEP_LINES = 400


def _rss_mb() -> float | None:
    try:
        for ln in open("/proc/self/status", encoding="utf-8"):
            if ln.startswith("VmRSS:"):
                return round(int(ln.split()[1]) / 1024, 1)
    except OSError:
        pass
    return None


def make_callback(data_dir, *, clock=time.time):
    path = Path(data_dir) / FILE
    last = {"stage": None, "t": 0.0}

    def cb(stage, pct, msg, stage_pct=None, skip_log=False):
        now = clock()
        if stage == last["stage"] and now - last["t"] < SAME_STAGE_EVERY_S:
            return
        last["stage"], last["t"] = stage, now
        rec = {
            "ts": time.strftime("%H:%M:%S", time.localtime(now)),
            "stage": stage,
            "pct": pct,
            "msg": str(msg)[:80],
            "rss_mb": _rss_mb(),
        }
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.debug("管道阶段轨迹写入失败: %s", e)

    return cb


def read_tail(data_dir, n: int = 10) -> list[dict]:
    try:
        lines = (Path(data_dir) / FILE).read_text(encoding="utf-8").splitlines()[-KEEP_LINES:]
    except OSError:
        return []
    out = []
    for ln in lines[-n:]:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out
