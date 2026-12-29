'运维告警外发(飞书): 数据体检异常、盘后管道失败、模型运行失败或跳过'
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path

from app.services.atomic_io import atomic_write_text

logger = logging.getLogger(__name__)

STATE_FILE = "ops_notify_state.json"
TITLE_PREFIX = "【涨停狙击手·运维】"
DEFAULT_COOLDOWN_S = 3600
KEY_KEEP_S = 7 * 86400
RECENT_KEEP = 20

SENT = "sent"
NOT_CONFIGURED = "not_configured"
SUPPRESSED = "suppressed"
FAILED = "failed"

_lock = threading.Lock()


def _data_dir(data_dir) -> Path:
    if data_dir is not None:
        return Path(data_dir)
    from app.config import settings

    return Path(settings.data_dir)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("读取运维外发状态失败(按空处理, 可能重复外发一次): %s", e)
        return {}


def _record(path: Path, entry: dict, key: str, delivered: bool) -> None:
    """持锁读-改-写。delivered=True 才刷新该 key 的去重时间。"""
    with _lock:
        st = _load(path)
        now = entry["ts"]
        keys = {k: v for k, v in (st.get("keys") or {}).items() if now - float(v) < KEY_KEEP_S}
        if delivered:
            keys[key] = now
        recent = ([entry] + list(st.get("recent") or []))[:RECENT_KEEP]
        atomic_write_text(
            path, json.dumps({"keys": keys, "recent": recent}, ensure_ascii=False)
        )


def _within_cooldown(path: Path, key: str, cooldown_s: int, now: float) -> bool:
    with _lock:
        last = (_load(path).get("keys") or {}).get(key)
    return last is not None and now - float(last) < cooldown_s


def notify(
    kind: str,
    title: str,
    body: str,
    *,
    key: str | None = None,
    cooldown_s: int = DEFAULT_COOLDOWN_S,
    data_dir=None,
) -> str:
    """外发一条运维告警, 返回结果码(SENT / NOT_CONFIGURED / SUPPRESSED / FAILED)。"""
    try:
        from app.services import preferences, webhook_adapter

        path = _data_dir(data_dir) / STATE_FILE
        key = key or f"{kind}:{title}"
        now = time.time()
        if _within_cooldown(path, key, cooldown_s, now):
            return SUPPRESSED
        entry = {"ts": now, "kind": kind, "title": title, "result": NOT_CONFIGURED}
        url = preferences.get_feishu_webhook_url()
        if not url:
            _record(path, entry, key, delivered=False)
            return NOT_CONFIGURED
        ok = webhook_adapter.send_feishu(
            url, TITLE_PREFIX + title, body, preferences.get_feishu_webhook_secret()
        )
        entry["result"] = SENT if ok else FAILED
        _record(path, entry, key, delivered=ok)
        if not ok:
            logger.warning("运维告警飞书外发失败: %s", title)
        return entry["result"]
    except Exception as e:
        logger.warning("运维告警外发异常(不影响调度): %s", e)
        return FAILED


def alarm(kind: str, title: str, detail, *, key: str | None = None, data_dir=None) -> str:
    """调度作业的失败/跳过: 记 WARNING 日志并外发, 同一 kind+key 当天只外发一次。

    key 缺省用 title; detail 可以是异常对象。
    """
    from datetime import date

    logger.warning("%s: %s", title, detail, exc_info=sys.exc_info()[0] is not None)
    return notify(kind, title, str(detail)[:300], key=f"{kind}:{key or title}:{date.today()}", data_dir=data_dir)


def status(data_dir=None) -> dict:
    """体检页用: 是否已配置、最近几次外发结果。不含 webhook 地址和密钥。"""
    from app.services import preferences

    st = _load(_data_dir(data_dir) / STATE_FILE)
    recent = list(st.get("recent") or [])
    return {
        "configured": bool(preferences.get_feishu_webhook_url()),
        "last": recent[0] if recent else None,
        "recent": recent[:5],
    }
