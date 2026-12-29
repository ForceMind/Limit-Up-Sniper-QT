from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

ARTIFACTS_DIRNAME = "artifacts"
_SUFFIX = ".npz"


_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


def digest_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def dir_for(data_dir) -> Path:
    return Path(data_dir) / ARTIFACTS_DIRNAME


def path_for(data_dir, sha: str) -> Path:
    """digest → 产物路径。**校验落在这里**, 因为这是全模块唯一构造路径的地方
    (判据同 `ModelStore._path`: "新写的调用方什么都不做, 会被拦住吗" → 是)。"""
    if not isinstance(sha, str) or not _DIGEST_RE.fullmatch(sha):
        # fullmatch 而非 match: `$` 会在结尾换行**之前**匹配, `"<64hex>\n"` 能骗过 `^...$`
        raise ValueError(f"非法产物 digest(需64位小写sha256): {sha!r}")
    return dir_for(data_dir) / f"{sha}{_SUFFIX}"


def exists(data_dir, sha: str) -> bool:
    try:
        return path_for(data_dir, sha).exists()
    except ValueError:
        return False


def put(data_dir, raw: bytes) -> str:
    '把内容存进库, 返回它的 digest'
    sha = digest_bytes(raw)
    p = path_for(data_dir, sha)
    if p.exists():
        return sha
    from app.services.atomic_io import atomic_write_bytes

    atomic_write_bytes(p, raw)
    logger.info("产物入库: %s (%d 字节)", sha[:12], len(raw))
    return sha


def put_file(data_dir, src) -> str:
    return put(data_dir, Path(src).read_bytes())


def read(data_dir, sha: str) -> bytes:
    """读产物。**缺失抛 FileNotFoundError**, 不返回空字节 —— 空权重会被下游
    当成"有权重"继续算, 那正是本次要根治的那类静默错误。"""
    p = path_for(data_dir, sha)
    if not p.exists():
        raise FileNotFoundError(f"产物不在库中: {sha}")
    return p.read_bytes()


def list_digests(data_dir) -> list[str]:
    d = dir_for(data_dir)
    if not d.exists():
        return []
    return sorted(p.stem for p in d.glob(f"*{_SUFFIX}")
                  if _DIGEST_RE.fullmatch(p.stem))


_CN_TZ = timezone(timedelta(hours=8))       # A股一律北京时间(同 model_runtime_view)


def scan(data_dir) -> list[dict]:
    '库内全部产物的 sha256/字节/mtime(**不读内容**)'
    out = []
    for sha in list_digests(data_dir):
        try:
            st = path_for(data_dir, sha).stat()
        except OSError as e:
            out.append({"sha256": sha, "bytes": None, "mtime": None,
                        "mtime_cn": "", "error": str(e)[:120]})
            continue
        out.append({
            "sha256": sha, "bytes": st.st_size, "mtime": st.st_mtime,
            "mtime_cn": datetime.fromtimestamp(st.st_mtime, _CN_TZ)
                                .isoformat(timespec="seconds"),
        })
    return out


def unreferenced(data_dir, referenced) -> list[dict]:
    '列出**没有任何模型引用**的产物'
    ref = {str(s) for s in (referenced or set())}
    return [a for a in scan(data_dir) if a["sha256"] not in ref]


def stat(data_dir, sha: str) -> dict:
    """产物的存在性与大小(给运维/查询面用, 不读内容)。"""
    try:
        p = path_for(data_dir, sha)
    except ValueError as e:
        return {"sha256": sha, "exists": False, "error": str(e)}
    if not p.exists():
        return {"sha256": sha, "exists": False, "bytes": None}
    return {"sha256": sha, "exists": True, "bytes": p.stat().st_size}
