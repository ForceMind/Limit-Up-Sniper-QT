'访问密码认证 — 单用户, 自托管场景'
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets as _secrets
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# PBKDF2 参数(NIST 推荐, 单次校验 ~100ms, 兼顾安全与响应)
_PBKDF2_ITER = 200_000
_SALT_LEN = 16
_TOKEN_BYTES = 32

# 会话有效期: 30 天(自托管单用户, 长一点减少重登频率)
SESSION_TTL = 30 * 24 * 3600

_lock = threading.Lock()
# 内存中的有效会话: { token: expire_ts }。进程重启后从磁盘恢复。
_sessions: dict[str, float] = {}


_cred_generation: int = 0


def _path() -> Path:
    from app.config import settings
    p = settings.data_dir / "user_data" / "auth.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> dict:
    p = _path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("auth.json 格式损坏: %s", e)
    return {}


def _save(data: dict) -> None:
    from app.services.atomic_io import atomic_write_text
    p = _path()

    atomic_write_text(p, json.dumps(data, indent=2, ensure_ascii=False))
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def _hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """返回 (salt_hex, hash_hex)。salt 为 None 时生成新 salt。"""
    if salt is None:
        salt = os.urandom(_SALT_LEN)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return salt.hex(), dk.hex()


def _verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    """恒定时间比较, 防时序攻击。"""
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return _secrets.compare_digest(actual, expected)


# ================================================================
# 密码管理
# ================================================================

def is_configured() -> bool:
    """是否已设置访问密码。"""
    d = _load()
    return bool(d.get("password_hash"))


def set_password(password: str) -> None:
    """设置/修改访问密码。清空所有现有会话(强制重新登录)。"""
    if len(password) < 6:
        raise ValueError("密码至少 6 位")
    global _cred_generation
    salt_hex, hash_hex = _hash_password(password)
    with _lock:
        _cred_generation += 1  # 代次递增: 使校验中的旧凭据登录在提交时被 CAS 拒绝
        _sessions.clear()  # 改密码 = 旧会话全部失效
        # 增量更新而非全量覆盖: 保留 admin_username 等其他字段
        # (曾致 reset-account 先改用户名后改密码时用户名被抹回 admin)
        d = _load()
        d.update({
            "password_hash": hash_hex,
            "password_salt": salt_hex,
            "updated_at": int(time.time()),
            "sessions": {},  # 清空持久化会话
        })
        _save(d)
    logger.info("访问密码已设置")


def bootstrap_from_env() -> bool:
    '首次初始化: 若环境变量 AUTH_PASSWORD 已配置且尚未设过密码, 则用它设密码'
    from app.config import settings

    pwd = (settings.auth_password or "").strip()
    if not pwd:
        return False
    if is_configured():
        # 已设过密码, 不覆盖 (避免环境变量反复重置用户在 UI 改的密码)
        return False
    try:
        set_password(pwd)
        logger.info("已用 AUTH_PASSWORD 环境变量初始化访问密码(仅首次)")
        return True
    except ValueError as e:
        # 密码不合规 (< 6 位), 记日志但不阻断启动
        logger.warning("AUTH_PASSWORD 初始化跳过: %s", e)
        return False


def get_admin_username() -> str:
    """管理员用户名(默认 admin, 可在设置改)。"""
    return str(_load().get("admin_username") or "admin")


def set_admin_username(username: str) -> None:
    username = (username or "").strip()
    if not (2 <= len(username) <= 32):
        raise ValueError("用户名需 2-32 位")
    with _lock:
        d = _load()
        d["admin_username"] = username
        _save(d)
    logger.info("管理员用户名已更新")


def verify_password(password: str) -> bool:
    """纯密码验证(**不创建会话**)。重新认证类场景(如改管理员账号)用这个 ——
    verify_and_create_session 会产生一个被丢弃的孤儿会话(评审P2)。"""
    d = _load()
    if not d.get("password_hash"):
        return False
    return _verify_password(password, d.get("password_salt", ""), d["password_hash"])


def verify_and_create_session(password: str, username: str | None = None) -> str | None:
    '验证(用户名+)密码, 成功则创建会话并返回 token, 失败返回 None'
    import hmac as _hmac

    with _lock:
        d = _load()
        gen_at_start = _cred_generation
        pw_hash = d.get("password_hash")
        pw_salt = d.get("password_salt", "")
        expect_user = str(d.get("admin_username") or "admin")
    if not pw_hash:
        return None
    if username is not None and not _hmac.compare_digest((username or "").strip(), expect_user):
        return None
    if not _verify_password(password, pw_salt, pw_hash):
        return None
    token = _secrets.token_urlsafe(_TOKEN_BYTES)
    expire = time.time() + SESSION_TTL
    with _lock:
        if _cred_generation != gen_at_start:
            # 校验期间密码被改 → 用的是旧凭据快照, 拒绝签发(CAS 失败)
            return None
        _sessions[token] = expire
        _persist_sessions_locked()
    return token


def revoke_session(token: str) -> None:
    """注销会话(登出)。"""
    with _lock:
        _sessions.pop(token, None)
        _persist_sessions_locked()


def is_valid_session(token: str) -> bool:
    """检查会话是否有效(存在且未过期)。过期则清理。"""
    if not token:
        return False
    with _lock:
        expire = _sessions.get(token)
        if expire is None:
            return False
        if time.time() > expire:
            _sessions.pop(token, None)
            _persist_sessions_locked()
            return False
        return True


def _persist_sessions_locked() -> None:
    """把当前内存会话写回 auth.json(需持锁调用)。"""
    d = _load()
    d["sessions"] = {t: exp for t, exp in _sessions.items()}
    _save(d)


def _restore_sessions() -> None:
    """启动时从 auth.json 恢复未过期会话(支持进程重启不丢登录态)。"""
    with _lock:
        d = _load()
        now = time.time()
        saved = d.get("sessions") or {}
        for token, expire in saved.items():
            if isinstance(expire, (int, float)) and expire > now:
                _sessions[token] = expire
        if len(_sessions) != len(saved):
            # 有过期会话被清理, 落盘一次
            _persist_sessions_locked()


# 模块加载时恢复会话
try:
    _restore_sessions()
except Exception as e:
    logger.warning("恢复会话失败: %s", e)
