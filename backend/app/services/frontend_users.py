'前端用户体系 — 复刻原「涨停狙击手」的 frontend 登录域(多用户注册/登录/token)'
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
TOKEN_TTL = 7 * 24 * 3600
                                     # httpOnly cookie 的 max_age 复用同一个数, 单一真源。
_TOKEN_TTL = TOKEN_TTL               # 旧名兼容, 模块内其余用法不用改
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_\-一-龥]{2,32}$")


def _store_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "frontend_users.json"


def _load(data_dir: str | Path) -> dict[str, Any]:
    p = _store_path(data_dir)
    if not p.exists():
        return {"users": {}, "tokens": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("frontend_users.json 损坏: %s", e)
        return {"users": {}, "tokens": {}}


def _save(data_dir: str | Path, data: dict[str, Any]) -> None:
    from app.services.atomic_io import atomic_write_text
    p = _store_path(data_dir)

    atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2))
    try:
        p.chmod(0o600)
    except OSError:
        pass


def _hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return salt.hex(), digest.hex()


def _prune_tokens(data: dict[str, Any]) -> None:
    now = time.time()
    tokens = data.get("tokens", {})
    stale = [t for t, info in tokens.items() if now - float(info.get("ts", 0)) > _TOKEN_TTL]
    for t in stale:
        tokens.pop(t, None)


def _note_login(user: dict[str, Any], ip: str, ua: str) -> None:
    """记录登录信息(后台可见的用户端收集信息)。保留最近 20 次。"""
    user["last_login_at"] = int(time.time())
    user["last_login_ip"] = ip
    user["last_login_ua"] = ua[:200]
    hist = user.setdefault("login_history", [])
    hist.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "ip": ip, "ua": ua[:200]})
    if len(hist) > 20:
        del hist[:-20]


def register(data_dir: str | Path, username: str, password: str,
             ip: str = "", ua: str = "") -> dict[str, Any]:
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        return {"status": "error", "reason": "用户名需 2-32 位字母/数字/下划线/中文"}
    if username.lower() in {"user", "admin", "account"}:
        # 保留名: "user"是后端匿名回退值(撞名会让公开路径误绑真实用户), admin/account同理
        return {"status": "error", "reason": "该用户名为系统保留, 请换一个"}
    if len(password or "") < 6:
        return {"status": "error", "reason": "密码至少 6 位"}
    with _LOCK:
        data = _load(data_dir)
        users = data.setdefault("users", {})
        if username in users:
            return {"status": "error", "reason": "用户名已存在"}


        try:
            cap = int(os.environ.get("MAX_FRONTEND_USERS", "500"))
        except ValueError:
            cap = 500
        if cap > 0 and len(users) >= cap:
            logger.warning("注册被拒: 用户容量已达上限 (%d)", cap)
            return {"status": "error", "reason": "注册人数已达上限, 请联系管理员"}
        salt, digest = _hash_password(password)
        users[username] = {
            "salt": salt, "hash": digest,
            "created_at": int(time.time()),
            "register_ip": ip, "register_ua": ua[:200],
            "banned": False,
            "profile": {"nickname": username, "capital_tier": ""},
        }
        _note_login(users[username], ip, ua)
        token = secrets.token_urlsafe(32)
        data.setdefault("tokens", {})[token] = {"username": username, "ts": time.time()}
        _prune_tokens(data)
        _save(data_dir, data)
    logger.info("前端用户注册成功: %s", username)
    return {"status": "ok", "token": token, "username": username}


def login(data_dir: str | Path, username: str, password: str,
          ip: str = "", ua: str = "") -> dict[str, Any]:
    username = (username or "").strip()
    with _LOCK:
        data = _load(data_dir)
        user = data.get("users", {}).get(username)
        if not user:
            return {"status": "error", "reason": "用户名或密码错误"}
        if user.get("banned"):
            return {"status": "error", "reason": "账号已被禁用"}
        _, digest = _hash_password(password or "", user["salt"])
        if not hmac.compare_digest(digest, user["hash"]):
            return {"status": "error", "reason": "用户名或密码错误"}
        _note_login(user, ip, ua)
        token = secrets.token_urlsafe(32)
        data.setdefault("tokens", {})[token] = {"username": username, "ts": time.time()}
        _prune_tokens(data)
        _save(data_dir, data)
    return {"status": "ok", "token": token, "username": username}


def set_password(data_dir: str | Path, username: str,
                 new_password: str | None = None) -> dict[str, Any]:
    """后台重置用户登录密码。new_password 为空 → 生成随机密码(返回明文供管理员转交)。

    重置即刻吊销该用户全部 token(强制用新密码重登)。返回 {status, username, password}。
    """
    generated = False
    pw = (new_password or "").strip()
    if not pw:
        # 随机 10 位(大小写字母+数字, 去易混字符), 供管理员一次性转交用户
        alphabet = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
        pw = "".join(secrets.choice(alphabet) for _ in range(10))
        generated = True
    elif len(pw) < 6:
        return {"status": "error", "reason": "密码至少 6 位"}
    with _LOCK:
        data = _load(data_dir)
        user = data.get("users", {}).get(username)
        if not user:
            return {"status": "error", "reason": "用户不存在"}
        salt, digest = _hash_password(pw)
        user["salt"], user["hash"] = salt, digest
        user["password_reset_at"] = int(time.time())
        # 吊销该用户全部 token(旧会话立即失效, 必须用新密码重登)
        tokens = data.get("tokens", {})
        for t in [t for t, info in tokens.items() if info.get("username") == username]:
            tokens.pop(t, None)
        _save(data_dir, data)
    logger.info("前端用户密码已重置: %s (random=%s)", username, generated)
    # 只有随机生成时才回传明文(自定义密码管理员自己知道, 不回显)
    return {"status": "ok", "username": username,
            "password": pw if generated else "", "generated": generated}


def set_banned(data_dir: str | Path, username: str, banned: bool) -> dict[str, Any]:
    """封禁/解封用户(封禁即刻吊销其全部 token)。"""
    with _LOCK:
        data = _load(data_dir)
        user = data.get("users", {}).get(username)
        if not user:
            return {"status": "error", "reason": "用户不存在"}
        user["banned"] = bool(banned)
        if banned:
            tokens = data.get("tokens", {})
            for t in [t for t, info in tokens.items() if info.get("username") == username]:
                tokens.pop(t, None)
        _save(data_dir, data)
    return {"status": "ok", "username": username, "banned": bool(banned)}


def delete_user(data_dir: str | Path, username: str) -> dict[str, Any]:
    """彻底删除用户(账号+全部token)。测试/临时账号清理用; 不删其模拟盘文件(留审计)。"""
    with _LOCK:
        data = _load(data_dir)
        if username not in data.get("users", {}):
            return {"status": "error", "reason": "用户不存在"}
        data["users"].pop(username, None)
        tokens = data.get("tokens", {})
        for t in [t for t, info in tokens.items() if info.get("username") == username]:
            tokens.pop(t, None)
        _save(data_dir, data)
    return {"status": "ok", "deleted": username}


def list_users(data_dir: str | Path) -> list[dict[str, Any]]:
    """后台用户列表(含收集的登录信息, 不含密码哈希)。"""
    data = _load(data_dir)
    out = []
    for name, u in data.get("users", {}).items():
        out.append({
            "username": name,
            "nickname": (u.get("profile") or {}).get("nickname", name),
            "capital_tier": (u.get("profile") or {}).get("capital_tier", ""),
            "created_at": u.get("created_at", 0),
            "banned": bool(u.get("banned", False)),
            "register_ip": u.get("register_ip", ""),
            "last_login_at": u.get("last_login_at", 0),
            "last_login_ip": u.get("last_login_ip", ""),
            "last_login_ua": u.get("last_login_ua", ""),
            "login_history": u.get("login_history", []),
        })
    out.sort(key=lambda x: x.get("last_login_at", 0), reverse=True)
    return out


def verify_token_ex(data_dir: str | Path, token: str) -> tuple[str | None, bool]:
    '`verify_token` 的完整版: 返回 `(username|None, 本次是否发生了滑动续期)`'
    if not token:
        return None, False
    data = _load(data_dir)
    info = data.get("tokens", {}).get(token)
    if not info:
        return None, False
    ts = float(info.get("ts", 0))
    now = time.time()
    if now - ts > TOKEN_TTL:
        return None, False
    renewed = False
    if now - ts > 86400:  # 距上次刷新超1天 → 滑动续期(节流写盘)
        with _LOCK:
            d2 = _load(data_dir)
            t2 = d2.get("tokens", {}).get(token)
            if t2:
                t2["ts"] = now
                _save(data_dir, d2)
                renewed = True
    return (str(info.get("username") or "") or None), renewed


def verify_token(data_dir: str | Path, token: str) -> str | None:
    'token 有效则返回 username, 否则 None(既有调用方的薄封装, 见 verify_token_ex)'
    return verify_token_ex(data_dir, token)[0]


def revoke_token(data_dir: str | Path, token: str) -> bool:
    '撤销一个 frontend token(登出): 从服务端 tokens 表移除使其立即失效(评审R5)'
    if not token:
        return False
    with _LOCK:
        data = _load(data_dir)
        if data.get("tokens", {}).pop(token, None) is not None:
            _save(data_dir, data)
            return True
    return False


def get_profile(data_dir: str | Path, username: str) -> dict[str, Any]:
    data = _load(data_dir)
    user = data.get("users", {}).get(username) or {}
    profile = user.get("profile", {}) or {}
    return {
        "username": username,
        "nickname": profile.get("nickname", username),
        "capital_tier": profile.get("capital_tier", ""),
        "created_at": user.get("created_at", ""),
    }


def update_profile(data_dir: str | Path, username: str, patch: dict[str, Any]) -> dict[str, Any]:
    allowed = {"nickname", "capital_tier"}
    with _LOCK:
        data = _load(data_dir)
        user = data.get("users", {}).get(username)
        if not user:
            return {"status": "error", "reason": "用户不存在"}
        profile = user.setdefault("profile", {})
        for k, v in (patch or {}).items():
            if k in allowed:
                profile[k] = v
        _save(data_dir, data)
    return {"status": "ok", "profile": get_profile(data_dir, username)}
