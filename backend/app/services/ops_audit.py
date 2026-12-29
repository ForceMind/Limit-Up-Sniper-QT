from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))
_lock = Lock()

#: 键名含这些子串的字段整个剔除(递归), 宁可少记不可泄密 —— 密钥纪律高于可观测性。
_SECRET_PAT = re.compile(r"password|passwd|token|secret|api_key|apikey|license|credential",
                         re.IGNORECASE)
_MAX_STR = 200          # 单字符串截断
_MAX_ITEMS = 30         # 列表/字典最多保留项数


def _dir(data_dir) -> Path:
    p = Path(data_dir) / "ops_audit"
    p.mkdir(parents=True, exist_ok=True)
    return p


def sanitize(obj, depth: int = 0):
    """精简 + 脱敏: 深拷贝语义, 不改原对象。深度/体积双限, 防把大曲线塞进账本。"""
    if depth > 4:
        return "<太深>"
    if isinstance(obj, dict):
        out = {}
        for i, (k, v) in enumerate(obj.items()):
            if i >= _MAX_ITEMS:
                out["…"] = f"<共{len(obj)}键>"
                break
            if _SECRET_PAT.search(str(k)):
                out[str(k)] = "<已剔除>"
                continue
            out[str(k)] = sanitize(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        if len(obj) > _MAX_ITEMS:
            return f"<{len(obj)}项列表>"
        return [sanitize(v, depth + 1) for v in obj]
    if isinstance(obj, str):
        return obj if len(obj) <= _MAX_STR else obj[:_MAX_STR] + f"…<共{len(obj)}字符>"
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:_MAX_STR]


def record(data_dir, *, actor: str, action: str, detail: dict | None = None,
           ok: bool = True, error: str = "") -> None:
    """追加一条操作记录。绝不抛出(审计失败不影响业务), 失败记 warning 不静默。"""
    try:
        rec = {
            "ts": datetime.now(_CN_TZ).isoformat(timespec="seconds"),
            "actor": str(actor or "?")[:64],
            "action": str(action or "?")[:128],
            "detail": sanitize(detail or {}),
            "ok": bool(ok),
        }
        if error:
            rec["error"] = str(error)[:300]
        path = _dir(data_dir) / f"{rec['ts'][:7]}.jsonl"
        line = json.dumps(rec, ensure_ascii=False)
        with _lock, path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        logger.warning("操作审计写入失败(业务不受影响, 但这条操作没了记录): %s", e)


def read(data_dir, *, limit: int = 100, offset: int = 0, actor: str = "",
         action: str = "", month: str = "") -> dict:
    """倒序分页读取(最新在前)。actor/action 为包含匹配。"""
    d = _dir(data_dir)
    files = sorted(d.glob("*.jsonl"), reverse=True)
    if month:
        files = [f for f in files if f.stem == month]
    rows: list[dict] = []
    for f in files:
        try:
            for ln in reversed(f.read_text(encoding="utf-8").strip().splitlines()):
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    continue
        except Exception:
            continue
    if actor:
        rows = [r for r in rows if actor in str(r.get("actor", ""))]
    if action:
        rows = [r for r in rows if action in str(r.get("action", ""))]
    return {"items": rows[offset: offset + limit], "total": len(rows),
            "months": sorted({f.stem for f in d.glob('*.jsonl')}, reverse=True)}


# —— 給 HTTP 中间件用的纯函数(好测, 也让中间件本体保持一句话) ————————————


_SKIP_PREFIXES = ("/api/remote/task", "/api/auth", "/static", "/assets")
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def should_log_http(method: str, path: str) -> bool:
    if method.upper() not in _MUTATING:
        return False
    if not path.startswith("/api/"):
        return False
    return not any(path.startswith(p) for p in _SKIP_PREFIXES)


def sanitize_query(qs: str) -> str:

    import urllib.parse as _up
    if not qs:
        return qs
    try:
        pairs = _up.parse_qsl(qs, keep_blank_values=True)
    except Exception:
        return "<解析失败>"
    out = []
    for k, v in pairs:
        out.append((k, "<已剔除>") if _SECRET_PAT.search(k) else (k, v))
    return _up.urlencode(out)[:_MAX_STR]


def resolve_actor(request) -> str:
    '从请求解析操作者身份'
    try:
        if request.headers.get("X-API-Key"):
            return "remote_api"
    except Exception:
        pass
    try:
        u = getattr(request.state, "frontend_username", "")
        if u:
            return f"front:{u}"
    except Exception:
        pass
    try:
        from app.api import auth as auth_api
        from app.services import auth as auth_service
        token = request.cookies.get(auth_api.COOKIE_NAME)
        if token and auth_service.is_valid_session(token):
            return f"admin:{auth_service.get_admin_username()}"
    except Exception:
        pass
    return "unauth"


class HttpOpsTimer:
    """with 计时, 中间件用。"""

    def __enter__(self):
        self._t = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.ms = int((time.perf_counter() - self._t) * 1000)
        return False
