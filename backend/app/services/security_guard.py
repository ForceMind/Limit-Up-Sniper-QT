'安全防护 — 访问日志 + 反扫描/爆破自动封禁 + IP 黑名单'
from __future__ import annotations

import atexit
import json
import logging
import os
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()

# 反扫描阈值: 60 秒窗口内同 IP 的 401/404 达到 30 次 → 封 24 小时
_WINDOW_SEC = 60
_ERR_THRESHOLD = 30
_BAN_SECONDS = 24 * 3600
_LOG_MAX_LINES = 20_000          # access_log.jsonl 最多保留行数
_LOG_TRIM_EVERY = 500            # 每写入 N 条检查一次截断

_err_hits: dict[str, deque] = defaultdict(deque)   # ip -> 时间戳队列(401/404)
_log_write_count = 0
_note_count = 0


_json_cache: dict[Path, tuple[tuple, object]] = {}
_json_cache_lock = threading.Lock()


def _read_json_cached(p: Path, default):
    """读小 JSON, 按文件 stat 三元组缓存解析结果。返回值**只读**, 调用方要改先拷贝。"""
    try:
        st = p.stat()
    except OSError:
        with _json_cache_lock:
            _json_cache.pop(p, None)
        return default
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _json_cache_lock:
        hit = _json_cache.get(p)
        if hit is not None and hit[0] == key:
            return hit[1]
    try:
        val = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default
    with _json_cache_lock:
        _json_cache[p] = (key, val)
    return val


def _invalidate_json_cache(p: Path) -> None:
    with _json_cache_lock:
        _json_cache.pop(p, None)


def _banned_path(data_dir) -> Path:
    return Path(data_dir) / "banned_ips.json"


def _log_path(data_dir) -> Path:
    return Path(data_dir) / "access_log.jsonl"


# ---------------------------------------------------------------------------
# IP 黑名单
# ---------------------------------------------------------------------------

def _whitelist_path(data_dir):
    from pathlib import Path
    return Path(data_dir) / "ip_whitelist.json"


def load_whitelist(data_dir) -> set:
    # 每次都构造**新的 set** 返回(缓存里存的是原始 list), 调用方 .add() 改不到缓存
    raw = _read_json_cached(_whitelist_path(data_dir), None)
    try:
        return set(raw) if raw is not None else set()
    except Exception:
        return set()


def add_whitelist(data_dir, ip: str) -> None:
    with _LOCK:
        wl = load_whitelist(data_dir)
        wl.add(ip)
        from app.services.atomic_io import atomic_write_text
        p = _whitelist_path(data_dir)
        atomic_write_text(p, json.dumps(sorted(wl)))
        _invalidate_json_cache(p)
        # 顺带解封
        banned = load_banned(data_dir)
        banned.pop(ip, None)
        _save_banned(data_dir, banned)


def remove_whitelist(data_dir, ip: str) -> bool:
    '从白名单移除一个IP, 返回是否真的移除了(不在白名单里返回 False, 不报错)'
    with _LOCK:
        wl = load_whitelist(data_dir)
        existed = ip in wl
        wl.discard(ip)
        from app.services.atomic_io import atomic_write_text
        p = _whitelist_path(data_dir)
        atomic_write_text(p, json.dumps(sorted(wl)))
        _invalidate_json_cache(p)
    return existed


def load_banned(data_dir) -> dict[str, dict]:
    # 浅拷贝返回: 调用方要 pop/赋值(ban_ip/unban_ip/过期解封), 直接给缓存对象会被改脏
    raw = _read_json_cached(_banned_path(data_dir), None)
    return dict(raw) if isinstance(raw, dict) else {}


def _save_banned(data_dir, banned: dict) -> None:

    from app.services.atomic_io import atomic_write_text
    p = _banned_path(data_dir)
    atomic_write_text(p, json.dumps(banned, ensure_ascii=False, indent=2))
    _invalidate_json_cache(p)


def is_banned(data_dir, ip: str) -> bool:
    if not ip:
        return False
    if ip in load_whitelist(data_dir):   # 白名单永不封禁
        return False
    banned = load_banned(data_dir)
    info = banned.get(ip)
    if not info:
        return False
    until = float(info.get("until", 0))
    if until and time.time() > until:
        # 过期自动解封
        with _LOCK:
            banned = load_banned(data_dir)
            banned.pop(ip, None)
            _save_banned(data_dir, banned)
        return False
    return True


def ban_ip(data_dir, ip: str, *, reason: str = "", hours: float = 24.0) -> dict:
    with _LOCK:
        banned = load_banned(data_dir)
        banned[ip] = {
            "reason": reason or "manual",
            "banned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "until": time.time() + hours * 3600 if hours > 0 else 0,  # 0 = 永久
        }
        _save_banned(data_dir, banned)
    logger.warning("IP 已封禁: %s (%s)", ip, reason)
    return banned[ip]


def unban_ip(data_dir, ip: str) -> bool:
    with _LOCK:
        banned = load_banned(data_dir)
        existed = banned.pop(ip, None) is not None
        _save_banned(data_dir, banned)
    return existed


# ---------------------------------------------------------------------------
# 反扫描(401/404 频率)
# ---------------------------------------------------------------------------

def note_error_response(data_dir, ip: str, status: int) -> None:
    """记录一次 401/404, 超阈值自动封禁。"""
    global _note_count
    if status not in (401, 404) or not ip:
        return
    if ip in load_whitelist(data_dir):   # 白名单不触发反扫描
        return
    now = time.time()
    with _LOCK:                          # _err_hits 多线程读写加锁(防竞态)
        q = _err_hits[ip]
        q.append(now)
        while q and now - q[0] > _WINDOW_SEC:
            q.popleft()
        over = len(q) >= _ERR_THRESHOLD
        # 定期清理过期/空 IP 条目, 防 _err_hits 在扫描攻击(大量不同IP)下无界增长(内存泄漏)。
        _note_count += 1
        if _note_count % 500 == 0:
            for k in [k for k, dq in _err_hits.items() if not dq or now - dq[-1] > _WINDOW_SEC]:
                _err_hits.pop(k, None)
    if over:
        ban_ip(data_dir, ip, reason=f"反扫描: {_WINDOW_SEC}s内{_ERR_THRESHOLD}次401/404(路径探测/爆破特征)")
        with _LOCK:
            _err_hits.pop(ip, None)


# ---------------------------------------------------------------------------
# 访问日志
# ---------------------------------------------------------------------------


_LOG_PENDING_MAX = 5000
_log_pending: list[tuple[str, dict]] = []
_log_pending_lock = threading.Lock()      # 只护 _log_pending / _log_inflight, 不含 IO
_log_file_lock = threading.Lock()         # 护实际落盘, 防写线程与背压线程交错写同一文件
_log_wake = threading.Event()
_log_idle = threading.Event()
_log_idle.set()
_log_thread: threading.Thread | None = None
_log_thread_pid: int | None = None
_log_inflight = 0                         # 已取出但尚未写完的批数
_log_backpressure = 0                     # 背压次数(可观测, 不是丢弃计数)


def _mark_idle_if_done() -> None:
    with _log_pending_lock:
        if not _log_pending and _log_inflight == 0:
            _log_idle.set()


def _write_log_batch(batch: list[tuple[str, dict]]) -> None:
    """一批记录按 data_dir 分组, 每组一次 open/write/close(而不是每条一次)。"""
    global _log_write_count, _log_inflight
    try:
        by_dir: dict[str, list[str]] = defaultdict(list)
        for dd, rec in batch:
            try:
                by_dir[dd].append(json.dumps(rec, ensure_ascii=False))
            except Exception:
                continue
        with _log_file_lock:
            for dd, lines in by_dir.items():
                try:
                    p = _log_path(dd)
                    with p.open("a", encoding="utf-8") as f:
                        f.write("\n".join(lines) + "\n")
                    _log_write_count += len(lines)
                    if _log_write_count >= _LOG_TRIM_EVERY:
                        _log_write_count = 0
                        _trim_log(p)
                except Exception:
                    pass
    finally:
        with _log_pending_lock:
            _log_inflight -= 1
        _mark_idle_if_done()


def _take_batch() -> list[tuple[str, dict]]:
    """取走当前积压并登记为 in-flight(取和登记必须同一把锁内, 否则 flush 会早退)。"""
    global _log_inflight
    with _log_pending_lock:
        batch = _log_pending[:]
        del _log_pending[:]
        _log_wake.clear()
        if batch:
            _log_inflight += 1
    return batch


def _log_worker() -> None:
    while True:
        _log_wake.wait()
        batch = _take_batch()
        if batch:
            _write_log_batch(batch)       # 内含 inflight 归还 + idle 判定
        else:
            _mark_idle_if_done()


def _ensure_log_worker() -> None:
    '按需起线程'
    global _log_thread, _log_thread_pid
    pid = os.getpid()
    if _log_thread is not None and _log_thread_pid == pid and _log_thread.is_alive():
        return
    with _LOCK:
        if _log_thread is not None and _log_thread_pid == pid and _log_thread.is_alive():
            return
        t = threading.Thread(target=_log_worker, name="access-log-writer", daemon=True)
        t.start()
        _log_thread, _log_thread_pid = t, pid


def log_access(data_dir, record: dict) -> None:
    """记录一条访问(尽力而为)。常态**不落盘**, 只入队, 由后台线程批量写。"""
    global _log_backpressure, _log_inflight
    overflow: list[tuple[str, dict]] = []
    try:
        with _log_pending_lock:
            _log_pending.append((str(data_dir), record))
            _log_idle.clear()
            _log_wake.set()
            if len(_log_pending) >= _LOG_PENDING_MAX:


                overflow = _log_pending[:]
                del _log_pending[:]
                _log_wake.clear()
                _log_inflight += 1
                _log_backpressure += 1
                if _log_backpressure % 100 == 1:
                    logger.warning("访问日志积压达 %d 条, 转同步写背压(第 %d 次)",
                                   _LOG_PENDING_MAX, _log_backpressure)
        _ensure_log_worker()
        if overflow:
            _write_log_batch(overflow)
    except Exception:
        pass


def flush_access_log(timeout: float = 2.0) -> bool:
    """等待积压写完。测试要"写完立刻读"、进程退出要保证不丢当前批, 都走这里。
    返回是否在 timeout 内清空。"""
    with _log_pending_lock:
        if not _log_pending and _log_idle.is_set():
            return True
        _log_wake.set()
    _ensure_log_worker()
    return _log_idle.wait(timeout)


atexit.register(lambda: flush_access_log(2.0))


def _trim_log(p: Path) -> None:
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
        if len(lines) > _LOG_MAX_LINES:
            # 原子写: 截断是"读全文→整体重写", 中途被杀会把访问日志砍成半截
            from app.services.atomic_io import atomic_write_text
            atomic_write_text(p, "\n".join(lines[-_LOG_MAX_LINES:]) + "\n")
    except Exception:
        pass


def read_access_log(data_dir, *, limit: int = 100, offset: int = 0,
                    ip: str = "", username: str = "", status: str = "",
                    path_kw: str = "") -> dict:
    '分页读取访问日志(最新在前)'
    flush_access_log(1.0)
    p = _log_path(data_dir)
    if not p.exists():
        return {"items": [], "total": 0}
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except Exception:
        return {"items": [], "total": 0}

    def _match(rec: dict) -> bool:
        if ip and rec.get("ip") != ip:
            return False
        if username and rec.get("username") != username:
            return False
        if path_kw and path_kw not in str(rec.get("path", "")):
            return False
        if status:
            sc = str(rec.get("status", ""))
            if status.endswith("xx"):
                if not sc.startswith(status[0]):
                    return False
            elif sc != status:
                return False
        return True

    matched: list[dict] = []
    for ln in reversed(lines):
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        if _match(rec):
            matched.append(rec)
    return {"items": matched[offset: offset + limit], "total": len(matched)}
