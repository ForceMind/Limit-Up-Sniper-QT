'按代码解析真实股票名(instruments 维表)'
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger(__name__)

# 进程内名字缓存: 股票名几乎不变, 缓存1小时。价值不只是快 —— DuckDB 共享连接
# 并发下查询偶发失败, 无缓存时名字会"闪成代码再变回来"(用户可见抖动); 失败回退缓存。
_NAME_CACHE: dict[str, str] = {}
_NAME_CACHE_TS: dict[str, float] = {}
_NAME_TTL = 3600.0
_NAME_LOCK = threading.Lock()


def _norm(code: Any) -> str:
    return str(code or "").strip().split(".")[0]


def resolve_stock_names(repo, codes: Iterable[Any]) -> dict[str, str]:
    '{code: 真实股票名}; 查不到的不在结果里'
    raw_list = [str(x or "").strip() for x in codes]
    wanted = {c for c in (_norm(x) for x in raw_list) if c}
    if not wanted:
        return {}
    now = time.time()
    with _NAME_LOCK:
        cached = {c: _NAME_CACHE[c] for c in wanted
                  if c in _NAME_CACHE and now - _NAME_CACHE_TS.get(c, 0) < _NAME_TTL}
    missing = wanted - set(cached)
    out = dict(cached)
    if missing:
        try:
            ph = ",".join("?" * len(missing))
            sql = f"SELECT symbol, name FROM instruments WHERE symbol IN ({ph})"
            # 优先走 repo 的线程安全查询入口(DuckDB 单连接非线程安全, 评审五轮P2)
            if hasattr(repo, "execute_all"):
                rows = repo.execute_all(sql, list(missing))
            else:
                rows = repo.execute_all(sql, list(missing))
            fresh = {_norm(sym): str(nm) for sym, nm in rows if nm}
            out.update(fresh)
            with _NAME_LOCK:
                for c, nm in fresh.items():
                    _NAME_CACHE[c] = nm
                    _NAME_CACHE_TS[c] = now
        except Exception as e:
            # 查询瞬时失败(共享连接并发等): 回退已有缓存, 名字不闪成代码
            logger.debug("股票名解析失败(回退缓存%d条): %s", len(cached), e)
            with _NAME_LOCK:   # 过期缓存也好过没有
                for c in missing:
                    if c in _NAME_CACHE:
                        out[c] = _NAME_CACHE[c]
    for raw in raw_list:            # 原始码别名(带交易所后缀等)
        nm = out.get(_norm(raw))
        if nm and raw and raw not in out:
            out[raw] = nm
    return out


def heal_names(repo, rows: list[dict], *, code_key: str = "code") -> None:
    """就地把每行的 name 用维表真名覆盖(真名查得到才覆盖)。修历史污染的展示出口用。"""
    if not rows:
        return
    names = resolve_stock_names(repo, (r.get(code_key) for r in rows if isinstance(r, dict)))
    if not names:
        return
    for r in rows:
        if not isinstance(r, dict):
            continue
        nm = names.get(_norm(r.get(code_key)))
        if nm:
            r["name"] = nm
