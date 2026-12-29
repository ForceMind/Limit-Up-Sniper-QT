"""QT 专用迁移。快照独立挂载，收包后先校验，重启时在打开数据库之前切换。"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path("/app/qt-transfer")
RESERVE = 1024**3
BLOCK = 1024**2
STAGE = ".qt-incoming"
PREVIOUS = ".qt-previous"
LOCAL = {
    STAGE,
    PREVIOUS,
    ".migrate_staging",
    ".env",
    ".deploy.lock",
    ".selfheal.log",
    ".selfheal-count",
}
DB = (".sqlite", ".sqlite3", ".db")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def local(name):
    return (
        name in LOCAL
        or name.startswith((".remote-", ".vault-", ".qt-"))
        or name.endswith(".migbak")
    )


def data_files(dd):
    def scan(p):
        for child in sorted(p.iterdir()):
            if p == dd and local(child.name):
                continue
            mode = child.lstat().st_mode
            check(stat.S_ISDIR(mode) or stat.S_ISREG(mode), "unsupported_entry")
            if stat.S_ISDIR(mode):
                yield from scan(child)
            else:
                yield child

    yield from scan(dd)


def inventory(dd):
    size = count = bars = days = enriched = 0
    groups = {}
    for p in data_files(dd):
        part = p.relative_to(dd).parts[0]
        n = p.stat().st_size
        count += 1
        size += n
        if part in {"kline_daily", "kline_daily_enriched", "barnn", "models", "news", "user_data"}:
            groups[part] = groups.get(part, 0) + n
        days += int(part == "kline_daily" and p.suffix == ".parquet")
        enriched += int(part == "kline_daily_enriched" and p.suffix == ".parquet")
        bars += int(part == "barnn" and bool(re.fullmatch(r"bars_\d{8}\.parquet", p.name)))
    return dict(
        files=count,
        bytes=size,
        groups=groups,
        data_free=shutil.disk_usage(dd).free,
        daily_files=days,
        enriched_files=enriched,
        bars_5m=bars,
        auth=(dd / "user_data/auth.json").is_file(),
        preferences=(dd / "user_data/preferences.json").is_file(),
        credentials_file=(dd / "user_data/secrets.json").is_file(),
    )


def mounted():
    return (
        ROOT.is_dir()
        and not ROOT.is_symlink()
        and (
            ROOT.is_mount()
            or any(
                row.split()[4] == str(ROOT)
                for row in Path("/proc/self/mountinfo").read_text().splitlines()
            )
        )
    )


def inspect_node(dd):
    from app.services.machine_info import machine_info

    m = machine_info(dd)
    versions = {
        "torch": "2.11.0",
        "numpy": "2.5.1",
        "lightgbm": "4.7.0",
        "scipy": "1.18.0",
        "pyarrow": "25.0.0",
        "pandas": "3.0.3",
    }
    ready = mounted()
    result = dict(
        data=inventory(dd),
        mounted=ready,
        transfer_free=shutil.disk_usage(ROOT).free if ready else None,
        t2=dict(
            scope="qt_container",
            python=m["system"]["python"],
            reference_python="3.12.16",
            cpu_supported=m["system"]["arch"] == "x86_64"
            and {"avx2", "fma"}.issubset(m["cpu"]["features"]),
            packages={k: m["packages"].get(k) for k in versions},
            reference=versions,
            missing=[k for k in versions if not m["packages"].get(k)],
            # QT 的分钟归档未记录原始 pc 或实际到达时间，不能推断开盘原始行情就绪。
            opening_0935_verified=False,
            independent_worker="unknown",
            benchmark_seconds=None,
        ),
    )
    if ready:
        result["switch"] = read_state()
        result["snapshots"] = [
            metadata(p.stem) for p in ROOT.glob("*.json") if re.fullmatch("[a-f0-9]{32}", p.stem)
        ]
    return result


def atomic_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def artifact(ref):
    check(isinstance(ref, str) and re.fullmatch("[a-f0-9]{32}", ref), "bad_id")
    return ROOT / (ref + ".tgz")


def metadata(ref):
    path = artifact(ref)
    data = json.loads(path.with_suffix(".json").read_bytes())
    check(
        data["id"] == ref and not path.is_symlink() and path.stat().st_size == data["size"],
        "bad_snapshot",
    )
    return data


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_space(path, n):
    check(shutil.disk_usage(path).free > n + RESERVE, "insufficient_space")


def snapshot_db(src, dst):
    with (
        contextlib.closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as db,
        contextlib.closing(sqlite3.connect(dst)) as cp,
    ):
        end = time.monotonic() + 90

        def tick(*args):
            check(time.monotonic() < end, "database_busy")

        db.backup(cp, pages=512, progress=tick)
        check(cp.execute("pragma quick_check").fetchall() == [("ok",)], "database_check")


def safe_name(name):
    parts = name.split("/")
    check(
        len(parts) > 1
        and parts[0] == "data"
        and not local(parts[1])
        and all(s not in {"", ".", ".."} for s in parts)
        and "\\" not in name
        and (os.name != "nt" or ":" not in name),
        "unsafe_path",
    )
    return Path(*parts[1:])


def unpack(path, out=None, limit=None):
    total = 0
    names = set()
    with tarfile.open(path, "r|gz") as tar:
        for member in tar:
            rel = safe_name(member.name)
            check(member.isfile() and rel not in names and not member.sparse, "unsafe_entry")
            names.add(rel)
            total += member.size
            check(limit is None or total <= limit, "expanded_size")
            with tar.extractfile(member) as src:
                if out is None:
                    while src.read(BLOCK):
                        pass
                else:
                    dst = out / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with dst.open("xb") as w:
                        os.chmod(dst, 0o600)
                        shutil.copyfileobj(src, w, BLOCK)
                    check(dst.stat().st_size == member.size, "truncated")
    check(Path("user_data/auth.json") in names, "missing_auth")
    return len(names), total


def snapshot(dd, role, ctx):
    import uuid

    check(role in ("recovery", "export"), "bad_role")
    info = inventory(dd)
    check(info["auth"], "missing_auth")
    check_space(ROOT, info["bytes"] + 2048 * info["files"])
    check(
        not any(
            m["role"] == role
            for m in (
                metadata(p.stem)
                for p in ROOT.glob("*.json")
                if re.fullmatch("[a-f0-9]{32}", p.stem)
            )
        ),
        "snapshot_exists",
    )
    ref = uuid.uuid4().hex
    path = artifact(ref)
    started = int(time.time())
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        archive = Path(tmp) / "snapshot.tgz"
        with tarfile.open(archive, "w:gz", compresslevel=1, dereference=True) as tar:
            for i, src in enumerate(data_files(dd)):
                if i % 256 == 0:
                    ctx.progress(
                        "pack", min(75, 75 * i // max(info["files"], 1)), "打包", skip_log=True
                    )
                    check_space(ROOT, 0)
                rel = src.relative_to(dd)
                name = "data/" + rel.as_posix()
                safe_name(name)
                if rel.as_posix() == "job_store/" + ctx.task_id + ".json":
                    continue
                if src.name.endswith(("-wal", "-shm", "-journal")) and src.name.rsplit("-", 1)[
                    0
                ].endswith(DB):
                    continue
                if src.name.endswith(DB):
                    cp = Path(tmp) / "database"
                    snapshot_db(src, cp)
                    tar.add(cp, arcname=name, recursive=False)
                    cp.unlink()
                else:
                    before = src.stat()
                    tar.add(src, arcname=name, recursive=False)
                    if rel.parts[0] in ("models", "user_data", "paper", "paper_accounts"):
                        check(src.stat().st_mtime_ns == before.st_mtime_ns, "changed_during_copy")
        ctx.progress("verify", 80, "校验备份")
        count, total = unpack(archive)
        meta = dict(
            id=ref,
            role=role,
            files=count,
            bytes=total,
            size=archive.stat().st_size,
            sha256=digest(archive),
            started=started,
            finished=int(time.time()),
        )
        os.chmod(archive, 0o600)
        os.replace(archive, path)
        atomic_json(path.with_suffix(".json"), meta)
        return meta


def source_address(url):
    u = urlsplit(url)
    check(
        u.scheme == "https"
        and u.hostname
        and not u.username
        and not u.password
        and u.port in (None, 443)
        and u.path in ("", "/")
        and not u.query
        and not u.fragment
        and re.fullmatch(r"[A-Za-z0-9.-]+", u.hostname),
        "bad_origin",
    )
    addresses = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    check(
        addresses and all(ipaddress.ip_address(x[4][0]).is_global for x in addresses), "bad_origin"
    )
    return "https://" + u.hostname


def download(src, key, meta, path, ctx):
    import httpx

    url = source_address(src) + "/api/remote/transfer/export/" + meta["id"]
    with (
        httpx.Client(timeout=90, trust_env=False, follow_redirects=False) as client,
        path.open("xb") as out,
    ):
        os.chmod(path, 0o600)
        size = meta["size"]
        for pos in range(0, size, 8 * BLOCK):
            end = min(pos + 8 * BLOCK, size) - 1
            ctx.progress("download", 5 + pos * 60 // size, "直传", skip_log=True)
            for attempt in range(3):
                out.seek(pos)
                out.truncate()
                try:
                    with client.stream(
                        "GET",
                        url,
                        headers={
                            "X-API-Key": key,
                            "Accept-Encoding": "identity",
                            "Range": f"bytes={pos}-{end}",
                        },
                    ) as res:
                        if res.status_code in (502, 503, 504, 520, 522, 524):
                            raise httpx.ReadError("upstream")
                        check(
                            res.status_code == 206
                            and res.headers.get("Content-Range") == f"bytes {pos}-{end}/{size}",
                            "range_error",
                        )
                        for chunk in res.iter_raw(BLOCK):
                            check(out.tell() + len(chunk) <= end + 1, "overflow")
                            out.write(chunk)
                    if out.tell() == end + 1:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(1 + attempt)
            else:
                raise ValueError("transfer_incomplete")
    check(digest(path) == meta["sha256"], "hash_mismatch")


def read_state():
    p = ROOT / "switch.json"
    return json.loads(p.read_bytes()) if p.exists() else {"state": "idle"}


def state(**values):
    atomic_json(ROOT / "switch.json", values)


def stage(dd, body, ctx):
    b = metadata(body["recovery"])
    check(b["role"] == "recovery" and digest(artifact(b["id"])) == b["sha256"], "recovery_required")
    meta = {k: body[k] for k in ("id", "bytes", "size", "sha256", "files")}
    artifact(meta["id"])
    check(
        all(type(meta[k]) is int and meta[k] > 0 for k in ("size", "bytes", "files"))
        and re.fullmatch("[0-9a-f]{64}", meta["sha256"]),
        "bad_manifest",
    )
    check_space(dd, meta["bytes"] + meta["size"] + meta["files"] * 4096)
    check_space(ROOT, meta["size"])
    check(read_state()["state"] == "idle" and not (dd / PREVIOUS).exists(), "switch_busy")
    incoming = dd / STAGE
    incoming.mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            archive = Path(tmp) / "in.tgz"
            download(body["source_url"], body["source_key"], meta, archive, ctx)
            ctx.progress("verify", 72, "校验摘要与归档")
            check(
                unpack(archive, incoming, meta["bytes"]) == (meta["files"], meta["bytes"]),
                "manifest_mismatch",
            )
            ctx.progress("staged", 95, "等待单独确认切换")
            state(state="staged", **meta, recovery=b["id"])
    except Exception:
        shutil.rmtree(incoming)
        raise
    return meta


def queue_switch(dd, op, ref, checksum):
    s = read_state()
    check(
        s["state"] == ("staged" if op == "apply" else "applied")
        and s["id"] == ref
        and s["sha256"] == checksum,
        "state_mismatch",
    )
    check((dd / STAGE if op == "apply" else dd / PREVIOUS).is_dir(), "missing_stage")
    trigger = dd / ".remote-update-trigger"
    check(not trigger.exists(), "update_pending")
    check(
        (dd / (STAGE if op == "apply" else PREVIOUS) / "user_data/auth.json").is_file(),
        "missing_auth",
    )
    old = s["state"]
    s["state"] = op
    state(**s)
    try:
        with tempfile.NamedTemporaryFile(dir=dd, prefix=".qt-trigger-", delete=False) as f:
            f.write(b"qt-migration-restart-v1\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            if os.name == "nt":
                os.rename(f.name, trigger)  # exclusive on Windows
            else:
                os.link(f.name, trigger)
        finally:
            Path(f.name).unlink(missing_ok=True)
    except Exception:
        s["state"] = old
        state(**s)
        raise
    return {"state": "restart_requested", "id": ref}


def activate(dd):
    """Only before the application imports any data store. Journal both rename phases."""
    s = read_state()
    op = s["state"]
    if op not in ("apply", "rollback", "moving", "installing"):
        return
    if op in ("apply", "rollback"):
        incoming = STAGE if op == "apply" else PREVIOUS
        holding = PREVIOUS if op == "apply" else STAGE
        check((dd / incoming).is_dir() and not (dd / holding).exists(), "bad_layout")
        s.update(state="moving", op=op)
        state(**s)
    incoming = dd / (STAGE if s["op"] == "apply" else PREVIOUS)
    holding = dd / (PREVIOUS if s["op"] == "apply" else STAGE)
    check(not incoming.is_symlink() and not holding.is_symlink(), "unsafe_layout")
    if s["state"] == "moving":
        holding.mkdir(mode=0o700, exist_ok=True)
        for p in sorted(dd.iterdir()):
            if not local(p.name):
                check(not (holding / p.name).exists(), "conflict")
                os.replace(p, holding / p.name)
        s["state"] = "installing"
        state(**s)
    if incoming.exists():
        for p in sorted(incoming.iterdir()):
            check(not local(p.name) and not (dd / p.name).exists(), "conflict")
            os.replace(p, dd / p.name)
        incoming.rmdir()
    s["state"] = "applied" if s["op"] == "apply" else "rolled_back"
    s["finished"] = int(time.time())
    state(**s)
