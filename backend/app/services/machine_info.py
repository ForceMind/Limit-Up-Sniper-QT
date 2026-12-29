"""Fixed, read-only inventory of the QT process namespace. No active probes."""

import os
import platform
import re
import shutil
from contextlib import suppress
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path


def _read(path):
    try:
        with Path(path).open(encoding="utf8", errors="replace") as stream:
            return stream.read(65536).strip()
    except OSError:
        return ""


def _number(path):
    raw = _read(path)
    return int(raw) if raw.isdecimal() and len(raw) <= 20 else None


def _disk(path):
    try:
        total, used, free = shutil.disk_usage(path)
        return {"total_bytes": total, "used_bytes": used, "free_bytes": free}
    except OSError:
        return None


def _cgroup():
    root = "/sys/fs/cgroup/"
    v2 = bool(
        _read(root + "cgroup.controllers") or _read(root + "memory.max") or _read(root + "cpu.max")
    )
    if v2:
        cpu = _read(root + "cpu.max").split()
        limit = _read(root + "memory.max")
        used = _number(root + "memory.current")
        swap = _number(root + "memory.swap.current")
    else:
        cpu = [_read(root + "cpu/cpu.cfs_quota_us"), _read(root + "cpu/cpu.cfs_period_us")]
        limit = _read(root + "memory/memory.limit_in_bytes")
        used = _number(root + "memory/memory.usage_in_bytes")
        swap = None
    quota = None
    if len(cpu) == 2 and all(s.isdecimal() and len(s) <= 20 and int(s) > 0 for s in cpu):
        quota = int(cpu[0]) / int(cpu[1])
    unlimited = limit == "max" or (
        not v2 and limit.isdecimal() and len(limit) <= 20 and int(limit) >= 2**60
    )
    return {
        "version": 2 if v2 else (1 if limit or cpu[0] else None),
        "cpu_quota_cores": quota,
        "cpu_unlimited": True if cpu and cpu[0] in ("max", "-1") else (False if quota else None),
        "memory_limit_bytes": int(limit)
        if not unlimited and limit.isdecimal() and len(limit) <= 20
        else None,
        "memory_unlimited": True if unlimited else (False if limit.isdecimal() else None),
        "memory_used_bytes": used,
        "swap_used_bytes": swap,
    }


def _versions():
    result = {}
    for name in (
        "torch",
        "numpy",
        "polars",
        "pandas",
        "pyarrow",
        "scipy",
        "lightgbm",
        "scikit-learn",
        "duckdb",
        "onnxruntime",
        "nvidia-cuda-runtime-cu12",
        "nvidia-cudnn-cu12",
    ):
        result[name] = None
        with suppress(OSError, ValueError, ImportError, KeyError):
            version = metadata.version(name)
            if version and re.fullmatch(r"[0-9][\w.+-]{0,79}", version):
                result[name] = version
    return result


def machine_info(data_dir):
    cpu = _read("/proc/cpuinfo").split("\n\n", 1)[0]
    fields = {
        k.strip(): v.strip() for k, _, v in (line.partition(":") for line in cpu.splitlines())
    }
    flags = fields.get("flags", fields.get("Features", "")).split()
    affinity = load = None
    with suppress(AttributeError, OSError):
        affinity = len(os.sched_getaffinity(0))
    with suppress(AttributeError, OSError):
        load = list(os.getloadavg())
    cg = _cgroup()
    bounds = [v for v in (affinity, os.cpu_count(), cg["cpu_quota_cores"]) if v is not None]
    mem = dict(re.findall(r"^(\w+):\s+(\d{1,18}) kB", _read("/proc/meminfo"), re.M))
    proc = dict(re.findall(r"^(\w+):\s+(\d{1,18})", _read("/proc/self/status"), re.M))
    net = [
        line.partition(":")[2].split()
        for line in _read("/proc/net/dev").splitlines()
        if ":" in line and line.partition(":")[0].strip() != "lo"
    ]
    counters = [r for r in net if len(r) >= 9 and r[0].isdecimal() and r[8].isdecimal()]
    os_name = re.search(r'^PRETTY_NAME="?([^"\n]+)', _read("/etc/os-release"), re.M)
    uptime = re.match(r"(\d+)", _read("/proc/uptime"))
    return {
        "scope": "qt_process_namespace",
        "sampled_at": datetime.now(UTC).isoformat(),
        "system": {
            "os": platform.system(),
            "distribution": os_name[1] if os_name else None,
            "kernel": platform.release(),
            "arch": platform.machine(),
            "uptime_s": int(uptime[1]) if uptime else None,
            "python": platform.python_version(),
        },
        "cpu": {
            "model": fields.get("model name"),
            "logical": os.cpu_count(),
            "affinity_count": affinity,
            "visible_upper_bound_cores": min(bounds, default=None),
            "load_1_5_15": load,
            "features": sorted(
                set(flags)
                & {"sse4_2", "avx", "avx2", "avx512f", "fma", "asimd", "avx512_bf16", "amx_bf16"}
            ),
        },
        "memory_kib": {
            k: int(mem[k]) if k in mem else None
            for k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
        },
        "process": {k: int(proc[k]) if k in proc else None for k in ("VmRSS", "VmSwap", "Threads")},
        "cgroup": cg,
        "disk": {"root": _disk("/"), "data": _disk(data_dir), "shm": _disk("/dev/shm")},
        "network": {
            "rx_bytes": sum(int(r[0]) for r in counters),
            "tx_bytes": sum(int(r[8]) for r in counters),
        }
        if counters
        else None,
        "nvidia_device_node_visible": _gpu_node(),
        "packages": _versions(),
    }


def _gpu_node():
    with suppress(OSError):
        return any(re.fullmatch(r"nvidia\d+", name) for name in os.listdir("/dev"))
    return None
