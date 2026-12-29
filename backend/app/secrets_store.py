'Key / 凭据本地存储(§14)'
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# 读改写串行化(评审R5 #8): save/clear 是 load→改→写, 并发下会丢更新;
# 且写入用原子写, 防崩溃/SIGTERM 打断留下截断的 secrets.json(丢 API Key/admin_path)。
_lock = threading.RLock()


def _path() -> Path:
    from app.config import settings
    p = settings.data_dir / "user_data" / "secrets.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load() -> dict:
    p = _path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("secrets.json malformed: %s", e)
    return {}


def save(updates: dict) -> dict:
    """合并写入(不会清掉未提及的字段)。返回新内容。"""
    from app.services.atomic_io import atomic_write_text
    with _lock:
        current = load()
        current.update({k: v for k, v in updates.items() if v is not None})
        p = _path()
        atomic_write_text(p, json.dumps(current, indent=2, ensure_ascii=False))
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
        return current


def clear(*keys: str) -> dict:
    """清掉指定字段(留空清全部)。"""
    from app.services.atomic_io import atomic_write_text
    with _lock:
        p = _path()
        if not p.exists():
            return {}
        if not keys:
            p.unlink()
            return {}
        current = load()
        for k in keys:
            current.pop(k, None)
        atomic_write_text(p, json.dumps(current, indent=2, ensure_ascii=False))
        return current


def get_ai_key() -> str:
    """取当前 AI Key:secrets.json 优先,否则 .env。"""
    val = load().get("ai_api_key")
    if val:
        return val
    from app.config import settings
    return settings.ai_api_key or ""


def get_ai_config(key: str, default: str = "") -> str:
    """取 AI 配置项:secrets.json 优先,否则 config。"""
    val = load().get(key)
    if val:
        return val
    from app.config import settings
    return getattr(settings, key, default) or default


def mask(key: str, prefix: int = 4, suffix: int = 4) -> str:
    """脱敏显示。"""
    if not key:
        return ""
    if len(key) <= prefix + suffix:
        return "•" * len(key)
    return f"{key[:prefix]}{'•' * 6}{key[-suffix:]}"
