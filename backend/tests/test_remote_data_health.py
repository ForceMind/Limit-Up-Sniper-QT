from __future__ import annotations

import types

import duckdb
import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR, close DOUBLE)")
    conn.executemany(
        "INSERT INTO kline_daily VALUES (?, ?, ?)",
        [("2026-10-14", f"{i:06d}", 1.0) for i in range(5)]
        + [("2026-10-13", f"{i:06d}", 1.0) for i in range(3)],
    )
    for d, n in (("2026-10-13", 80), ("2026-10-14", 83)):
        p = tmp_path / "kline_daily_enriched" / f"date={d}"
        p.mkdir(parents=True)
        pl.DataFrame({"symbol": [f"{i:06d}" for i in range(n)], "close": [1.0] * n}).write_parquet(
            p / "part.parquet"
        )
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path),
        db=conn,
        execute_all=lambda sql, params=None: conn.execute(sql, params or []).fetchall(),
    )
    app.state.strategy_engine = None
    app.state.scheduler = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _post(env, task, **body):
    return env.client.post(
        "/api/remote/task", json={"task": task, **body}, headers={"X-API-Key": _KEY}
    )


def test_pipeline_diag_reports_per_day_rows_and_scheduler_state(env):
    r = _post(env, "pipeline_diag")
    assert r.status_code == 200, r.text
    d = r.json()
    assert (
        d["kline_daily_rows"][0] == ["2026-10-14", 5] and ["2026-10-13", 3] in d["kline_daily_rows"]
    )
    assert d["enriched_rows"][0] == ["2026-10-14", 83] and ["2026-10-13", 80] in d["enriched_rows"]
    assert d["scheduler"] is None, "调度器没起来必须如实报 None, 不能省略"
    assert isinstance(d["recent_jobs"], list) and "pipeline_schedule" in d


def test_overview_diag_flags_sparse_partitions_as_unavailable(env, monkeypatch):
    from app.services.screener import ScreenerService

    def _load(self, day):
        return pl.read_parquet(
            env.dd / "kline_daily_enriched" / f"date={day.isoformat()}" / "part.parquet"
        )

    monkeypatch.setattr(ScreenerService, "_load_enriched_for_date", _load)
    r = _post(env, "overview_diag")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["pick"]["status"] == "unavailable" and "稀疏" in d["pick"]["reason"]
    assert (
        d["days"][0]["rows"] in (80, 83)
        and d["days"][0]["non_null"]["close"] == d["days"][0]["rows"]
    )


def test_barnn_archive_audit_separates_untraded_from_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR, volume DOUBLE)")
    conn.executemany(
        "INSERT INTO kline_daily VALUES (?, ?, ?)",
        [
            ("2026-09-30", "000001", 10.0),
            ("2026-09-30", "600001", 10.0),
            ("2026-09-30", "688001", 10.0),
            ("2026-09-30", "300001", 10.0),
            ("2026-09-30", "000002", 0.0),
        ],
    )
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    pl.DataFrame({"symbol": ["000001", "600001", "000002"]}).write_parquet(
        bdir / "bars_20260930.parquet"
    )
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path),
        execute_all=lambda sql, params=None: conn.execute(sql, params or []).fetchall(),
    )
    app.state.strategy_engine = None
    app.state.scheduler = None
    r = TestClient(app).post(
        "/api/remote/task",
        json={"task": "barnn_archive_audit", "day": "2026-09-30"},
        headers={"X-API-Key": _KEY},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["daily_traded"] == 4 and d["traded_not_in_archive"] == 2
    assert d["missing_by_board"] == {"科创板688": 1, "创业板30": 1}
    assert d["in_archive_not_traded"] == 1
    assert d["coverage_of_traded"] == 0.5


def test_proc_diag_reports_process_and_never_raises(env):
    r = _post(env, "proc_diag")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["pid"] > 0 and d["rss_mb"] > 0 and d["uptime_s"] >= 0
    assert "cgroup" in d and "host_mem_used_pct" in d, "读不到 cgroup 也要如实说明, 不省略字段"


def test_proc_diag_falls_back_to_proc_without_psutil(env, monkeypatch):
    import builtins

    real = builtins.__import__

    def no_psutil(name, *a, **k):
        if name == "psutil":
            raise ImportError("模拟生产镜像没有 psutil")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_psutil)
    r = _post(env, "proc_diag")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["source"].startswith("/proc") and d["pid"] > 0 and "started_at" in d


def test_mem_profile_finds_big_objects_and_does_not_raise(env):
    import numpy as np

    big = pl.DataFrame({"a": np.arange(2_000_000, dtype="int64")})
    arr = np.zeros(3_000_000, dtype="float64")
    r = _post(env, "mem_profile")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["polars_dataframes"]["top"] and d["polars_dataframes"]["top"][0]["mb"] >= 15, (
        "最大的 DataFrame 必须在榜首"
    )
    assert "无法按对象统计" in d["numpy_arrays"], 'numpy 看不到就如实说看不到, 不报"0 个"冒充没有'
    assert "modules_loaded" in d
    assert d["duckdb"].get("memory_limit"), (
        f"必须读到 DuckDB 的 memory_limit(它决定会不会撑爆容器): {d['duckdb']}"
    )
    del big


def test_mem_profile_trim_option_never_raises(env):
    r = _post(env, "mem_profile", trim="1")
    assert r.status_code == 200, r.text
    assert "malloc_trim" in r.json(), (
        "传了 trim 就必须有 malloc_trim 结果(成功或如实报错), 不能静默省略"
    )


def test_machine_info_auth_and_scope(env, monkeypatch):
    from app.services import machine_info as mi

    monkeypatch.setenv("PRIVATE_TOKEN", "hidden-sentinel")
    assert env.client.post("/api/remote/task", json={"task": "machine_info"}).status_code in (401, 403)
    sample = {
        "/proc/cpuinfo": "model name : Test CPU\nflags : avx avx2 fma\nSerial : hidden-sentinel",
        "/proc/meminfo": "MemTotal: 8192 kB\nMemAvailable: 2048 kB",
        "/sys/fs/cgroup/cpu.max": "150000 100000",
        "/sys/fs/cgroup/memory.max": "2306867200",
        "/proc/net/dev": "hidden-sentinel: 123 0 0 0 0 0 0 0 500",
        "/proc/self/status": "VmRSS: 123 kB\nThreads: 3",
    }
    monkeypatch.setattr(mi, "_read", lambda p: sample.get(p, ""))
    monkeypatch.setattr(mi.metadata, "version", lambda name: "2.11.0+cpu")
    r = _post(env, "machine_info", path="hidden-sentinel", command="hidden-sentinel")
    assert r.status_code == 200
    assert "hidden-sentinel" not in r.text and _KEY not in r.text
    d = r.json()
    assert d["cpu"]["model"] == "Test CPU"
    assert d["cpu"]["features"] == ["avx", "avx2", "fma"]
    assert d["cgroup"]["cpu_quota_cores"] == 1.5
    assert d["cgroup"]["memory_limit_bytes"] == 2306867200
    assert d["memory_kib"]["MemAvailable"] == 2048
    assert d["process"]["Threads"] == 3
    assert d["network"] == {"rx_bytes": 123, "tx_bytes": 500}
    assert d["packages"]["torch"] == "2.11.0+cpu"


def test_machine_info_partial_and_unlimited(env, monkeypatch):
    from app.services import machine_info as mi

    def missing(name):
        raise mi.metadata.PackageNotFoundError(name)

    sample = {}
    monkeypatch.setattr(mi, "_read", lambda p: sample.get(p, ""))
    monkeypatch.setattr(mi.metadata, "version", missing)
    d = _post(env, "machine_info").json()
    assert d["packages"]["torch"] is None and d["network"] is None
    assert d["cgroup"]["version"] is None and d["cgroup"]["memory_unlimited"] is None
    sample.update({"/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "-1",
                   "/sys/fs/cgroup/memory/memory.limit_in_bytes": "9223372036854771712"})
    assert mi._cgroup()["version"] == 1 and mi._cgroup()["memory_limit_bytes"] is None
    sample.update({"/sys/fs/cgroup/cpu.max": "max 100000", "/sys/fs/cgroup/memory.max": "max"})
    assert mi._cgroup()["cpu_unlimited"] and mi._cgroup()["memory_unlimited"]
    sample["/sys/fs/cgroup/cpu.max"] = "100 0"
    assert mi._cgroup()["cpu_quota_cores"] is None


def test_machine_info_local_inventory(env):
    d = _post(env, "machine_info").json()
    assert d["scope"] == "qt_process_namespace"
    assert d["disk"]["data"]["total_bytes"] > 0
    assert d["system"]["python"]
    assert d["packages"]["polars"] == pl.__version__
    assert str(env.dd) not in str(d)
