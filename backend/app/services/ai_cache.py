'AI 响应缓存(队列#9, Commercial移植)'
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path

from app.services.safe_ids import UnsafeEntityId, safe_entity_path

logger = logging.getLogger(__name__)

_TTL = 7 * 24 * 3600   # 缓存7天(新闻分析结论时效内可复用)


STREAM_TTL = 15 * 60

# key 恒为 md5 十六进制摘要(见 _key), 比通用 id 白名单更窄——直接按这个格式收紧。
_KEY_RE = re.compile(r"^[0-9a-f]{32}$")


def _key(model: str, messages) -> str:
    raw = model + "|" + json.dumps(messages, ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _path(data_dir, key: str) -> Path:
    'key → 缓存文件路径(`{key前2位}/{key}.json` 两级分片)'
    return safe_entity_path(
        Path(data_dir) / "ai_cache", key,
        lambda k: f"{k[:2]}/{k}.json",
        id_re=_KEY_RE, entity_name="缓存 key",
    )


def get(data_dir, model: str, messages) -> str | None:
    entry = get_fresh_entry(data_dir, model, messages)
    return entry.get("content") if entry else None


def get_stream_entry(data_dir, model: str, messages, *,
                     ttl_s: float = STREAM_TTL, touch: bool = True) -> dict | None:
    '流式分析用的读取: 自带较短 TTL, 且**命中即续期**'
    if not data_dir:
        return None
    try:
        p = _path(data_dir, _key(model, messages))
        if not p.exists():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        born = float(d.get("ts", 0))
        if time.time() - born > ttl_s:
            return None
        if touch:
            # 只刷 ts, 保留 created_at(前端要显示"生成于几点", 那是**初次生成**的时间,
            # 不是最后一次命中的时间 —— 显示成后者会让用户以为刚算过, 又是一种撒谎)。
            d.setdefault("created_at", born)
            d["ts"] = time.time()
            try:
                p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            except Exception as e:
                logger.debug("ai_cache 续期跳过: %s", e)
        d.setdefault("created_at", born)
        return d
    except Exception:
        return None


def get_fresh_entry(data_dir, model: str, messages) -> dict | None:
    '同 `get` 但返回**整条记录**(含写入时的 function)'
    if not data_dir:
        return None
    try:
        p = _path(data_dir, _key(model, messages))
        if not p.exists():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        if time.time() - d.get("ts", 0) > _TTL:
            return None
        return d
    except Exception:
        return None


def put(data_dir, model: str, messages, content: str, *,
        function: str = "", purpose: str = "") -> None:
    if not data_dir or not content:
        return
    try:
        p = _path(data_dir, _key(model, messages))
        p.parent.mkdir(parents=True, exist_ok=True)   # _path() 不再顺带建目录(见其 docstring)
        p.write_text(json.dumps({
            "ts": time.time(), "content": content,
            "model": model, "function": function, "purpose": purpose,
        }, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.debug("ai_cache 写入跳过: %s", e)


def stats(data_dir) -> dict:
    d = Path(data_dir) / "ai_cache"
    if not d.exists():
        return {"entries": 0}
    return {"entries": sum(1 for _ in d.glob("**/*.json"))}


def list_entries(data_dir, limit: int = 100) -> list[dict]:
    """后台 AI 缓存查看: 列条目(不含全文, 只给预览+元数据), 最新在前。"""
    d = Path(data_dir) / "ai_cache"
    if not d.exists():
        return []
    out = []
    for f in d.glob("**/*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        content = str(j.get("content") or "")
        out.append({
            "key": f.stem,
            "ts": j.get("ts", 0),
            "model": j.get("model", ""),
            "function": j.get("function", ""),
            "purpose": j.get("purpose", ""),
            "chars": len(content),
            "preview": content[:120],
        })
    out.sort(key=lambda x: x.get("ts", 0), reverse=True)
    return out[:limit]


def get_entry(data_dir, key: str) -> dict | None:
    '取单条完整内容(后台查看全文)'
    try:
        p = _path(data_dir, key)
    except UnsafeEntityId as e:
        logger.warning("拒绝按非法 key 读取 ai_cache 条目: %s", e)
        return None
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def delete(data_dir, key: str) -> bool:
    """同 get_entry: key 来自 `/ai_cache/{key}` 路由 URL, 非法 key 按"无此条目可删"
    处理(该路由历来对不存在的 key 也只是返回 deleted=False, 语义不变)。"""
    try:
        p = _path(data_dir, key)
    except UnsafeEntityId as e:
        logger.warning("拒绝按非法 key 删除 ai_cache 条目: %s", e)
        return False
    try:
        if p.exists():
            p.unlink()
            return True
    except Exception:
        pass
    return False


def clear(data_dir) -> int:
    d = Path(data_dir) / "ai_cache"
    if not d.exists():
        return 0
    n = 0
    for f in d.glob("**/*.json"):
        try:
            f.unlink()
            n += 1
        except Exception:
            pass
    return n
