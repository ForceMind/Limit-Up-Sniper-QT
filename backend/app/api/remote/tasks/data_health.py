'数据健康诊断任务(只读)'

from __future__ import annotations

from app.api.remote.tasks import Ctx, register


@register("overview_diag")
def overview_diag(c: Ctx) -> dict:


    import time as _t
    from datetime import date as _d

    from app.services.overview_daily_factors import INDICATOR_COLS, pick_prev_complete_day
    from app.services.screener import ScreenerService
    from app.services.trade_calendar import cn_now, prev_trading_day

    repo = c.request.app.state.repo
    svc = ScreenerService(repo)
    today = cn_now().date()
    base = repo.store.data_dir / "kline_daily_enriched"
    dirs = sorted(p.name[5:] for p in base.glob("date=*"))
    out: dict = {
        "task": c.task,
        "today": str(today),
        "dir_count": len(dirs),
        "last_dirs": dirs[-8:],
        "days": [],
    }
    cols = (
        "close",
        "volume",
        "change_pct",
        *INDICATOR_COLS,
        "high_60d",
        "low_60d",
        "vol_ratio_5d",
        "signal_limit_up",
        "signal_broken_limit_up",
        "signal_n_day_high",
    )
    for ds in dirs[-6:][::-1]:
        item: dict = {"day": ds}
        t0 = _t.perf_counter()
        try:
            part = base / f"date={ds}" / "part.parquet"
            item["part_bytes"] = part.stat().st_size if part.exists() else None
            df = svc._load_enriched_for_date(_d.fromisoformat(ds))
            item["rows"] = df.height
            item["non_null"] = {
                k: int(df.height - df[k].null_count()) for k in cols if k in df.columns
            }
            item["missing_cols"] = [k for k in cols if k not in df.columns]
        except Exception as e:
            item["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        item["load_s"] = round(_t.perf_counter() - t0, 2)
        out["days"].append(item)
    try:
        exp = prev_trading_day(today)
    except Exception:
        exp = None
    pick = pick_prev_complete_day(svc, repo.store.data_dir, today, exp)
    out["expected_prev"] = str(exp) if exp else None
    out["pick"] = {k: v for k, v in pick.items() if k != "df"}
    return out


@register("pipeline_diag")
def pipeline_diag(c: Ctx) -> dict:


    import json as _json

    import polars as _pl

    from app.services import preferences as _prefs
    from app.services.pipeline_jobs import job_store

    repo = c.request.app.state.repo
    out: dict = {"task": c.task}
    try:
        out["pipeline_schedule"] = _prefs.get_pipeline_schedule()
        out["minute_sync"] = {
            "enabled": _prefs.get_minute_sync_enabled(),
            "days": _prefs.get_minute_sync_days(),
        }
    except Exception as e:
        out["pipeline_schedule"] = {"error": str(e)[:120]}
    sch = getattr(c.request.app.state, "scheduler", None)
    if sch is None:
        out["scheduler"] = None  # 调度器没起来(main.py 启动失败时为 None)
    else:
        out["scheduler"] = {
            "running": bool(getattr(sch, "running", None)),
            "jobs": [
                {"id": j.id, "next": str(j.next_run_time)}
                for j in sch.get_jobs()
                if j.id in ("daily_pipeline", "pre_market_instruments", "qt_data_sync")
            ],
        }
    jobs = []
    try:
        for s in job_store.list_recent(int(c.q("jobs", 12) or 12)):
            full = job_store.get(s["id"]) or {}
            logs = full.get("log") or []
            jobs.append(
                {
                    **{
                        k: s.get(k)
                        for k in (
                            "id",
                            "type",
                            "status",
                            "stage",
                            "started_at",
                            "finished_at",
                            "duration_s",
                            "error",
                        )
                    },
                    "result": _json.dumps(full.get("result"), ensure_ascii=False, default=str)[
                        :300
                    ],
                    "log_tail": [
                        str(x)[: int(c.q("log_width", 160) or 160)]
                        for x in logs[-int(c.q("log_lines", 4) or 4) :]
                    ],
                }
            )
    except Exception as e:
        jobs = [{"error": f"{type(e).__name__}: {str(e)[:160]}"}]
    out["recent_jobs"] = jobs
    try:
        rows = repo.execute_all(
            "SELECT date, COUNT(*) FROM kline_daily GROUP BY date ORDER BY date DESC LIMIT 25"
        )
        out["kline_daily_rows"] = [[str(r[0]), int(r[1])] for r in rows]
    except Exception as e:
        out["kline_daily_rows"] = {"error": str(e)[:160]}
    base = repo.store.data_dir / "kline_daily_enriched"
    enr = []
    for d in sorted(p.name[5:] for p in base.glob("date=*"))[-25:][::-1]:
        part = base / f"date={d}" / "part.parquet"
        try:
            enr.append([d, int(_pl.scan_parquet(str(part)).select(_pl.len()).collect().item())])
        except Exception as e:
            enr.append([d, f"error: {str(e)[:60]}"])
    out["enriched_rows"] = enr
    return out


@register("data_health")
def data_health(c: Ctx) -> dict:
    # **只读**: 数据健康中心体检(与 GET /api/data/health 同一份逻辑), 外加每项上次状态变化时间。不写任何文件、不发告警。
    from app.services import data_health as _dh

    repo = c.request.app.state.repo
    health = _dh.compute_health(repo, getattr(c.request.app.state, "scheduler", None))
    state = _dh.load_state(repo.store.data_dir)
    for it in health["items"]:
        it["since"] = (state.get(it["key"]) or {}).get("since")
    return {"task": c.task, **health}


@register("barnn_archive_audit")
def barnn_archive_audit(c: Ctx) -> dict:


    from collections import Counter

    import polars as _pl

    repo = c.request.app.state.repo
    day = str(c.q("day", "") or "")
    if len(day) != 10:
        return {"task": c.task, "error": "需要参数 day=YYYY-MM-DD"}
    path = repo.store.data_dir / "barnn" / f"bars_{day.replace('-', '')}.parquet"
    if not path.exists():
        return {"task": c.task, "day": day, "error": "归档文件不存在"}
    arc = _pl.read_parquet(str(path), columns=["symbol"])
    got = {str(s)[:6] for s in arc["symbol"].unique().to_list()}
    rows = repo.execute_all("SELECT symbol, volume FROM kline_daily WHERE date = ?", [day])
    daily = {str(r[0])[:6]: float(r[1] or 0) for r in rows}
    traded = {s for s, v in daily.items() if v > 0}
    miss = sorted(traded - got)

    def _kind(s: str) -> str:
        return (
            "科创板688"
            if s.startswith("688")
            else "创业板30"
            if s.startswith("30")
            else "北交所"
            if s[:1] in "489"
            else "沪主板6"
            if s[:1] == "6"
            else "深主板0"
            if s[:1] == "0"
            else "其他"
        )

    return {
        "task": c.task,
        "day": day,
        "archive_symbols": len(got),
        "daily_rows": len(daily),
        "daily_traded": len(traded),
        "traded_not_in_archive": len(miss),
        "coverage_of_traded": round(1 - len(miss) / max(1, len(traded)), 4),
        "missing_by_board": dict(Counter(_kind(s) for s in miss)),
        "missing_sample": miss[:30],
        "in_archive_not_traded": len(got - traded),
    }


@register("proc_diag")
def proc_diag(c: Ctx) -> dict:


    import os as _os
    import time as _t
    from pathlib import Path as _P

    def _rd(path: str):
        try:
            return _P(path).read_text(encoding="utf-8").strip()
        except Exception:
            return None

    def _kb(txt: str | None, key: str):
        for ln in (txt or "").splitlines():
            if ln.startswith(key):
                return int(ln.split()[1])
        return None

    out: dict = {
        "task": c.task,
        "now": _t.strftime("%Y-%m-%d %H:%M:%S"),
        "pid": _os.getpid(),
        "loadavg": [round(x, 2) for x in getattr(_os, "getloadavg", lambda: ())()],
    }
    try:
        import psutil as _ps

        p = _ps.Process()
        started = p.create_time()
        out["rss_mb"] = round(p.memory_info().rss / 1048576, 1)
        out["threads"] = p.num_threads()
        vm = _ps.virtual_memory()
        out["host_mem_total_mb"], out["host_mem_used_pct"] = round(vm.total / 1048576), vm.percent
        out["source"] = "psutil"
    except ImportError:
        try:
            started = _P("/proc/self").stat().st_ctime
        except Exception:
            started = _t.time()
        rss = _kb(_rd("/proc/self/status"), "VmRSS:")
        out["rss_mb"] = round(rss / 1024, 1) if rss else None
        mi = _rd("/proc/meminfo")
        tot, av = _kb(mi, "MemTotal:"), _kb(mi, "MemAvailable:")
        out["host_mem_total_mb"] = round(tot / 1024) if tot else None
        out["host_mem_used_pct"] = round(100 * (1 - av / tot), 1) if tot and av else None
        out["source"] = "/proc(无 psutil)"
    try:
        from app.services import pipeline_trace
        out["pipeline_trace_tail"] = pipeline_trace.read_tail(c.dd, 12)   # 手动管道的最近阶段与当时 RSS(重启后仍在)
    except Exception as e:
        out["pipeline_trace_tail"] = f"读取失败: {type(e).__name__}"
    out["env_malloc_arena_max"] = _os.environ.get("MALLOC_ARENA_MAX")   # 镜像里是否真的带上了
    out["started_at"] = _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(started))
    out["uptime_s"] = int(_t.time() - started)
    cg: dict = {}
    for k, path in (
        ("memory_max", "/sys/fs/cgroup/memory.max"),
        ("memory_current", "/sys/fs/cgroup/memory.current"),
        ("memory_events", "/sys/fs/cgroup/memory.events"),
        ("v1_limit", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ("v1_usage", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
        ("v1_oom", "/sys/fs/cgroup/memory/memory.oom_control"),
    ):
        v = _rd(path)
        if v is not None:
            cg[k] = v.replace("\n", "; ")
    out["cgroup"] = cg or "未读到 cgroup 文件"
    return out


@register("mem_profile")
def mem_profile(c: Ctx) -> dict:


    import gc
    import sys as _sys
    import time as _t
    from pathlib import Path as _P

    t0 = _t.perf_counter()
    out: dict = {"task": c.task}

    def _rd(path: str):
        try:
            return _P(path).read_text(encoding="utf-8")
        except Exception:
            return None

    # 可选 trim=1: 调一次 glibc malloc_trim(0), 报前后 RSS/Swap。用来验证"启动峰值被分配器留住没还给系统"这个假设;
    # 不改任何业务状态, 最坏情况是这次调用本身花几百毫秒。
    if str(c.q("trim", "") or "") in ("1", "true", "yes"):

        def _mem() -> dict:
            roll0 = _rd("/proc/self/smaps_rollup") or ""
            return {
                ln.split(":")[0]: round(int(ln.split()[1]) / 1024, 1)
                for ln in roll0.splitlines()
                if ln.split(":")[0] in ("Rss", "Anonymous", "Swap") and len(ln.split()) >= 2
            }

        try:
            import ctypes

            before = _mem()
            t1 = _t.perf_counter()
            ret = ctypes.CDLL("libc.so.6").malloc_trim(0)
            out["malloc_trim"] = {
                "before_mb": before,
                "returned": ret,
                "after_mb": _mem(),
                "took_s": round(_t.perf_counter() - t1, 2),
            }
        except Exception as e:
            out["malloc_trim"] = {"error": f"{type(e).__name__}: {str(e)[:100]}"}
    roll = _rd("/proc/self/smaps_rollup")
    if roll:
        keep = ("Rss", "Pss", "Anonymous", "Shared_Clean", "Private_Clean", "Private_Dirty", "Swap")
        out["smaps_mb"] = {
            ln.split(":")[0]: round(int(ln.split()[1]) / 1024, 1)
            for ln in roll.splitlines()
            if ln.split(":")[0] in keep and len(ln.split()) >= 2
        }
    big = (
        "torch",
        "lightgbm",
        "sklearn",
        "scipy",
        "numpy",
        "polars",
        "duckdb",
        "pandas",
        "pyarrow",
        "xgboost",
        "onnxruntime",
    )
    out["modules_loaded"] = [m for m in big if m in _sys.modules]

    frames, tensors = [], {"count": 0, "mb": 0.0, "top": []}
    try:
        import polars as _pl
    except Exception:
        _pl = None
    _torch = _sys.modules.get("torch")
    for o in gc.get_objects():
        try:
            if _pl is not None and isinstance(o, _pl.DataFrame):
                frames.append((o.estimated_size() / 1048576, o.shape, list(o.columns)[:4]))
            elif (
                _torch is not None
                and _torch.is_tensor(o)
                and o.numel() * o.element_size() > 1048576
            ):
                mb = o.numel() * o.element_size() / 1048576
                tensors["count"] += 1
                tensors["mb"] += mb
                tensors["top"].append((round(mb, 1), tuple(o.shape)))
        except Exception:
            continue
    frames.sort(key=lambda x: -x[0])
    out["polars_dataframes"] = {
        "count": len(frames),
        "total_mb": round(sum(f[0] for f in frames), 1),
        "top": [{"mb": round(m, 1), "shape": s, "cols": cols} for m, s, cols in frames[:12]],
    }
    out["numpy_arrays"] = (
        "gc 不跟踪 ndarray(无循环引用), 无法按对象统计; 用 smaps 的 Anonymous 与上面的合计对比, 差值多半在 numpy/malloc 里"
    )
    tensors["mb"] = round(tensors["mb"], 1)
    tensors["top"] = sorted(tensors["top"], reverse=True)[:8]
    out["torch_tensors_gt1mb"] = tensors if _torch is not None else "torch 未加载"
    # DuckDB 的缓冲区不在 Python 对象里, gc 找不到; 走 repository 门面查(只读系统表, 不碰业务表; 项目棘轮禁止给 repo.db 起别名)
    duck: dict = {}
    try:
        repo = c.request.app.state.repo
        duck["memory_limit"] = repo.execute_all("SELECT current_setting('memory_limit')")[0][0]
        duck["threads"] = repo.execute_all("SELECT current_setting('threads')")[0][0]
        duck["memory_mb_by_tag"] = {
            r[0]: round(r[1] / 1048576, 1)
            for r in repo.execute_all(
                "SELECT tag, memory_usage_bytes FROM duckdb_memory() WHERE memory_usage_bytes > 0"
            )
        }
        duck["temp_files"] = list(
            repo.execute_all(
                "SELECT count(*), coalesce(sum(size), 0) FROM duckdb_temporary_files()"
            )[0]
        )
        duck["views"] = repo.execute_all("SELECT count(*) FROM duckdb_views() WHERE NOT internal")[
            0
        ][0]
    except Exception as e:
        duck["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    out["duckdb"] = duck
    try:
        from app.services import data_cache

        out["data_cache_entries"] = len(
            getattr(data_cache, "_CACHE", {}) or getattr(data_cache, "_cache", {}) or {}
        )
    except Exception:
        pass
    out["gc_objects_total"] = len(gc.get_objects())
    out["elapsed_s"] = round(_t.perf_counter() - t0, 1)
    return out


@register("machine_info")
def machine_info(c: Ctx) -> dict:
    from app.services.machine_info import machine_info as collect

    return {"task": c.task, **collect(c.dd)}
