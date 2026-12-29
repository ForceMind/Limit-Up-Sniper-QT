'数据健康中心: 体检判定与"状态变化才告警"'

from __future__ import annotations

import types
from datetime import date, datetime, timedelta

import duckdb
import polars as pl
import pytest

from app.services import alert_store, control_store
from app.services import data_health as dh

HOLIDAYS = {date(2026, 10, d) for d in range(1, 9)}


def _is_td(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def _prev_td(d):
    d = d - timedelta(days=1)
    while not _is_td(d):
        d -= timedelta(days=1)
    return d


CAL = {"is_trading_day": _is_td, "prev_trading_day": _prev_td, "is_trading_time": lambda now: False}
AFTER_CLOSE = datetime(2026, 10, 15, 16, 30)
MORNING = datetime(2026, 10, 15, 10, 0)

HEALTHY = {
    "2026-09-28": 5200,
    "2026-09-29": 5200,
    "2026-09-30": 5200,
    "2026-10-09": 5200,
    "2026-10-12": 5200,
    "2026-10-13": 5200,
    "2026-10-14": 5200,
    "2026-10-15": 5200,
}
SPARSE = {
    "2026-09-25": 5200,
    "2026-09-28": 5200,
    "2026-09-29": 80,
    "2026-09-30": 80,
    "2026-10-09": 80,
    "2026-10-12": 80,
    "2026-10-13": 83,
    "2026-10-14": 80,
    "2026-10-15": 80,
}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    control_store.reset_connections_for_tests()
    monkeypatch.setattr(control_store, "_enabled", {})
    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    yield
    control_store.reset_connections_for_tests()


def _check(counts, now=AFTER_CLOSE):
    exp = dh.expected_settled_day(now, _is_td, _prev_td)
    return dh.check_rows_by_date("daily_k", "全市场日K", counts, exp, _prev_td)


def test_production_shaped_sparse_daily_k_is_stale_with_reason():
    it = _check(SPARSE)
    assert it["status"] == dh.STALE
    assert it["as_of"] == "2026-09-28"
    assert "2026-09-28" in it["reason"] and "2026-10-15" in it["reason"]
    assert it["detail"]["ref_rows"] == 5200


def test_healthy_daily_k_is_ok():
    it = _check(HEALTHY)
    assert (it["status"], it["as_of"], it["reason"]) == (dh.OK, "2026-10-15", "")


def test_one_thin_day_inside_window_is_degraded_not_stale():
    counts = {**HEALTHY, "2026-10-13": 80}
    it = _check(counts)
    assert it["status"] == dh.DEGRADED and "2026-10-13 仅 80 行" in it["reason"]


def test_missing_day_inside_window_is_degraded():
    counts = {k: v for k, v in HEALTHY.items() if k != "2026-10-13"}
    it = _check(counts)
    assert it["status"] == dh.DEGRADED and "2026-10-13 缺失" in it["reason"]


def test_before_settle_time_does_not_expect_today():
    counts = {k: v for k, v in HEALTHY.items() if k != "2026-10-15"}
    assert _check(counts, MORNING)["status"] == dh.OK
    assert _check(counts, AFTER_CLOSE)["status"] == dh.STALE


def test_empty_is_unavailable_never_ok():
    assert _check({})["status"] == dh.UNAVAILABLE


def _repo(tmp_path, daily, enriched=None, boom=False):
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR)")
    for d, n in daily.items():
        conn.executemany(
            "INSERT INTO kline_daily VALUES (?, ?)", [(d, f"{i:06d}") for i in range(n)]
        )
    for d, n in (enriched or {}).items():
        p = tmp_path / "kline_daily_enriched" / f"date={d}"
        p.mkdir(parents=True)
        pl.DataFrame({"symbol": [f"{i:06d}" for i in range(n)]}).write_parquet(p / "part.parquet")

    def run(sql, params=None):
        if boom:
            raise RuntimeError("库不可用")
        return conn.execute(sql, params or []).fetchall()

    return types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), execute_all=run)


def _stub_others(monkeypatch):
    monkeypatch.setattr(
        dh, "_check_pipeline", lambda *a, **k: dh._item("pipeline", "盘后数据管道", dh.OK)
    )
    monkeypatch.setattr(
        dh, "_check_upstream", lambda: dh._item("upstream", "上游取数(必盈)", dh.OK)
    )
    monkeypatch.setattr(
        dh, "_check_realtime", lambda *a, **k: dh._item("realtime", "全市场实时快照", dh.OK)
    )


def test_compute_health_reads_real_tables_and_reports_sparse_as_stale(tmp_path, monkeypatch):
    _stub_others(monkeypatch)
    repo = _repo(tmp_path, SPARSE, enriched=SPARSE)
    h = dh.compute_health(repo, now=AFTER_CLOSE, cal=CAL)
    by = {i["key"]: i for i in h["items"]}
    assert by["daily_k"]["status"] == dh.STALE and by["enriched"]["status"] == dh.STALE
    assert h["overall"] == dh.STALE


def test_table_read_failure_is_unavailable_not_silently_ok(tmp_path, monkeypatch):
    _stub_others(monkeypatch)
    h = dh.compute_health(_repo(tmp_path, HEALTHY, boom=True), now=AFTER_CLOSE, cal=CAL)
    daily = next(i for i in h["items"] if i["key"] == "daily_k")
    assert daily["status"] == dh.UNAVAILABLE and "体检失败" in daily["reason"]


def test_overall_is_worst_item():
    assert dh.worst([dh._item("a", "A", dh.OK), dh._item("b", "B", dh.DEGRADED)]) == dh.DEGRADED
    assert dh.worst([dh._item("a", "A", dh.DEGRADED), dh._item("b", "B", dh.STALE)]) == dh.STALE
    assert dh.worst([]) == dh.OK


def _h(**status):
    return {"items": [dh._item(k, k, s, f"{k}:{s}") for k, s in status.items()]}


def test_alert_only_on_transition_then_silent_then_reminder_then_recovery():
    t0 = 1_000_000.0
    a, st = dh.plan_alerts(_h(daily_k=dh.OK), {}, t0)
    assert a == []
    a, st = dh.plan_alerts(_h(daily_k=dh.STALE), st, t0 + 600)
    assert len(a) == 1 and a[0]["level"] == "error" and a[0]["rule_id"] == "data_health:daily_k"
    a, st = dh.plan_alerts(_h(daily_k=dh.STALE), st, t0 + 1200)
    assert a == []
    a, st = dh.plan_alerts(_h(daily_k=dh.STALE), st, t0 + 600 + dh.REMIND_EVERY_S + 1)
    assert len(a) == 1
    a, st = dh.plan_alerts(_h(daily_k=dh.DEGRADED), st, t0 + 99999)
    assert len(a) == 1 and a[0]["level"] == "warning"
    a, st = dh.plan_alerts(_h(daily_k=dh.OK), st, t0 + 100000)
    assert len(a) == 1 and a[0]["level"] == "info" and "恢复" in a[0]["title"]
    a, st = dh.plan_alerts(_h(daily_k=dh.OK), st, t0 + 100600)
    assert a == []


def test_run_check_end_to_end_writes_alert_once_and_persists_state(tmp_path, monkeypatch):
    _stub_others(monkeypatch)
    monkeypatch.setattr(dh, "_calendar", lambda: CAL)
    monkeypatch.setattr("app.services.trade_calendar.cn_now", lambda: AFTER_CLOSE)
    repo = _repo(tmp_path, SPARSE, enriched=HEALTHY)
    h1 = dh.run_check(repo)
    assert h1["overall"] == dh.STALE
    evs = alert_store.list_recent(tmp_path, source="data_health")
    assert len(evs) == 1 and "全市场日K" in evs[0]["title"] and evs[0]["level"] == "error"
    dh.run_check(repo)
    assert len(alert_store.list_recent(tmp_path, source="data_health")) == 1
    assert dh.load_state(tmp_path)["daily_k"]["status"] == dh.STALE


def test_run_check_survives_alert_write_failure(tmp_path, monkeypatch):
    _stub_others(monkeypatch)
    monkeypatch.setattr(dh, "_calendar", lambda: CAL)
    monkeypatch.setattr("app.services.trade_calendar.cn_now", lambda: AFTER_CLOSE)

    def boom(*a, **k):
        raise OSError("磁盘满")

    monkeypatch.setattr(alert_store, "append_many", boom)
    h = dh.run_check(_repo(tmp_path, SPARSE, enriched=SPARSE))
    assert h["overall"] == dh.STALE


def _jobs(monkeypatch, summaries):
    from app.services import pipeline_jobs

    monkeypatch.setattr(pipeline_jobs.job_store, "list_recent", lambda n=20: summaries)


def _j(status, type_="pipeline", **kw):
    return {
        "id": "j",
        "type": type_,
        "status": status,
        "stage": kw.get("stage", "x"),
        "started_at": "2026-10-15T07:30:00Z",
        "finished_at": None,
        "error": kw.get("error"),
    }


def test_pipeline_failed_is_degraded_with_stage_and_error(monkeypatch):
    _jobs(
        monkeypatch, [_j("failed", stage="fetch_daily", error="PartialSyncError"), _j("succeeded")]
    )
    it = dh._check_pipeline(AFTER_CLOSE, CAL, None)
    assert (
        it["status"] == dh.DEGRADED
        and "fetch_daily" in it["reason"]
        and "PartialSyncError" in it["reason"]
    )
    assert it["detail"]["consecutive_not_succeeded"] == 1


def test_pipeline_succeeded_running_and_empty(monkeypatch):
    _jobs(monkeypatch, [_j("succeeded")])
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None)["status"] == dh.OK
    _jobs(monkeypatch, [_j("running")])
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None)["status"] == dh.OK
    _jobs(monkeypatch, [_j("failed", type_="other")])
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None)["status"] == dh.UNAVAILABLE


def test_upstream_only_biying_breaker_decides_status(monkeypatch):
    from app.data_providers import http_client

    st = {"requests": 1, "errors": 0, "http_4xx": 0, "short_circuited": 0, "rpm_used_1min": 0}
    monkeypatch.setattr(
        http_client,
        "all_stats",
        lambda: {
            "biying": {**st, "breaker_state": "closed"},
            "news:sina": {**st, "breaker_state": "open"},
        },
    )
    assert dh._check_upstream()["status"] == dh.OK
    monkeypatch.setattr(
        http_client, "all_stats", lambda: {"biying": {**st, "breaker_state": "open"}}
    )
    it = dh._check_upstream()
    assert it["status"] == dh.DEGRADED and "必盈" in it["reason"]


def _arch(bdir, d, n=200):
    """真 parquet 归档(体检现在会读标的数判覆盖率; 原来的 b"x" 假文件读不出, 会如实报"无法判定")。"""
    pl.DataFrame({"symbol": [f"{i:06d}" for i in range(n)], "close": [1.0] * n}).write_parquet(
        bdir / f"bars_{d}.parquet"
    )


def test_archive_missing_day_is_degraded(tmp_path):
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    for d in (
        "20261014",
        "20261013",
        "20261012",
        "20261009",
    ):
        _arch(bdir, d)
    it = dh._check_archive(tmp_path, AFTER_CLOSE, CAL)
    assert it["status"] == dh.DEGRADED and "2026-09-30" in it["reason"]
    _arch(bdir, "20260930")
    assert dh._check_archive(tmp_path, AFTER_CLOSE, CAL)["status"] == dh.OK
    assert dh._check_archive(tmp_path / "nope", AFTER_CLOSE, CAL) is None


def test_realtime_stale_in_session_and_skipped_outside(monkeypatch):
    from app.services import market_snapshot

    cal = {**CAL, "is_trading_time": lambda now: True}
    monkeypatch.setattr(market_snapshot, "snapshot_age_s", lambda: 999.0)
    assert dh._check_realtime(MORNING, cal)["status"] == dh.STALE
    monkeypatch.setattr(market_snapshot, "snapshot_age_s", lambda: None)
    assert dh._check_realtime(MORNING, cal)["status"] == dh.UNAVAILABLE
    monkeypatch.setattr(market_snapshot, "snapshot_age_s", lambda: 5.0)
    assert dh._check_realtime(MORNING, cal)["status"] == dh.OK
    assert dh._check_realtime(MORNING, CAL)["status"] == dh.OK


def test_archive_as_of_is_iso_date(tmp_path):
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    for d in ("20261014", "20261013", "20261012", "20261009", "20260930"):
        _arch(bdir, d)
    assert dh._check_archive(tmp_path, AFTER_CLOSE, CAL)["as_of"] == "2026-10-14"


def _failed_job(finished="2026-10-27T09:12:45Z"):
    return {
        "id": "j",
        "type": "pipeline",
        "status": "failed",
        "stage": "sync_minute",
        "started_at": "2026-10-27T08:45:00Z",
        "finished_at": finished,
        "error": "x",
    }


def test_pipeline_item_recovers_when_a_later_manual_run_finished(tmp_path, monkeypatch):
    """手动 sync_pipeline 不进任务列表: 定时那次失败之后, 阶段轨迹里有更晚的 done, 就按已恢复显示(否则页面一直挂着过期的异常)。"""
    import os

    from app.services import pipeline_trace

    _jobs(monkeypatch, [_failed_job()])
    cb = pipeline_trace.make_callback(tmp_path)
    cb("sync_daily", 12, "获取日K")
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None, tmp_path)["status"] == dh.DEGRADED, (
        "轨迹没走到 done: 仍是失败"
    )
    cb("done", 100, "完成")
    f = tmp_path / pipeline_trace.FILE
    os.utime(f, (1_900_000_000, 1_900_000_000))
    it = dh._check_pipeline(AFTER_CLOSE, CAL, None, tmp_path)
    assert it["status"] == dh.OK and "手动运行已完成" in it["reason"]
    os.utime(f, (1_700_000_000, 1_700_000_000))
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None, tmp_path)["status"] == dh.DEGRADED
    assert dh._check_pipeline(AFTER_CLOSE, CAL, None)["status"] == dh.DEGRADED, (
        "没有 data_dir 时保持原行为"
    )


ARCH_FULL = ("20261014", "20261013", "20261012", "20261009", "20260930")


def test_archive_low_coverage_is_degraded_with_counts(tmp_path):
    """达标线(80%)放行但缺标的的归档: 原来体检报 OK 且永不再补; 现在报 degraded 并写明标的数/参照数。"""
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    for d in ARCH_FULL:
        _arch(bdir, d, n=200 if d != "20261012" else 170)
    it = dh._check_archive(tmp_path, AFTER_CLOSE, CAL)
    assert it["status"] == dh.DEGRADED
    assert "覆盖率偏低: 2026-10-12(170/200)" in it["reason"]
    assert it["detail"]["low_coverage"] == [{"day": "2026-10-12", "symbols": 170, "ref": 200}]


def test_archive_low_coverage_listed_alongside_missing(tmp_path):
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    for d in ARCH_FULL[:-1]:
        _arch(bdir, d, n=200 if d != "20261013" else 150)
    reason = dh._check_archive(tmp_path, AFTER_CLOSE, CAL)["reason"]
    assert "缺失或残缺: 2026-09-30" in reason and "覆盖率偏低: 2026-10-13(150/200)" in reason


def test_archive_unreadable_is_unknown_not_ok_not_missing(tmp_path):
    bdir = tmp_path / "barnn"
    bdir.mkdir()
    for d in ARCH_FULL:
        _arch(bdir, d)
    (bdir / "bars_20261009.parquet").write_bytes(b"x" * 99999)
    it = dh._check_archive(tmp_path, AFTER_CLOSE, CAL)
    assert it["status"] == dh.DEGRADED and "覆盖率无法判定" in it["reason"] and "2026-10-09" in it["reason"]
    assert it["detail"]["missing_days"] == [] and it["detail"]["low_coverage"] == []
