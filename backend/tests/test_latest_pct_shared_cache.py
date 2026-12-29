from __future__ import annotations

import threading
import time
from datetime import date
from types import SimpleNamespace

import duckdb
import polars as pl
import pytest

from app.services import rotation

D = [date(2026, 9, 21), date(2026, 9, 22), date(2026, 9, 23), date(2026, 9, 24), date(2026, 9, 25)]


_WIN = """(close / LAG(close) OVER (PARTITION BY symbol ORDER BY date) - 1) * 100 AS pct,
                        ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn"""
OLD_SECTORS = f"""SELECT symbol, pct FROM (
                 SELECT symbol, date,
                        {_WIN}
                 FROM kline_daily
               ) WHERE rn = 1 AND pct IS NOT NULL"""
OLD_ROTATION = f"""SELECT symbol, date, close, pct FROM (
                 SELECT symbol, date, close,
                        {_WIN}
                 FROM kline_daily
               ) WHERE rn <= 2 AND pct IS NOT NULL"""
OLD_DETAIL = f"""SELECT symbol, pct, close FROM (
                 SELECT symbol, close,
                        {_WIN}
                 FROM kline_daily WHERE symbol IN (?,?,?)
               ) WHERE rn = 1 AND pct IS NOT NULL"""


def _kline() -> pl.DataFrame:
    rows = []
    for dt, px in zip(D, (10, 11, 12, 11, 12.1)):
        rows.append(("000001", dt, px))
    for dt, px in zip(D[:4], (20, 21, 22, 23)):
        rows.append(("000002", dt, px))
    rows.append(("000003", D[4], 5.0))
    rows.append(("000004", D[3], 8.0))
    rows.append(("000004", D[4], 8.8))
    return pl.DataFrame(rows, schema=["symbol", "date", "close"], orient="row")


class FakeRepo:
    def __init__(self, data_dir="/data/a", sleep=0.0, fail=False, kline=None):
        self.store = SimpleNamespace(data_dir=data_dir)
        self.con = duckdb.connect()
        self.con.register("k", (kline if kline is not None else _kline()).to_arrow())
        self.con.execute("CREATE VIEW kline_daily AS SELECT * FROM k")
        self.calls = 0
        self.sleep = sleep
        self.fail = fail
        self._lock = threading.Lock()

    def execute_all(self, sql, params=None):
        with self._lock:
            self.calls += 1
        if self.sleep:
            time.sleep(self.sleep)
        if self.fail:
            raise RuntimeError("查询失败 xyz")
        return self.con.execute(sql, params or []).fetchall()


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(rotation, "_latest_entry", None)


def _norm(rows):
    return sorted(tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in rows)


def test_synthetic_data_really_covers_edge_rows():
    """防"数据没覆盖边角"的假测试: 停牌股 rn=1 不是全市场最新日, 新股行被 NULL 过滤。"""
    got = rotation._latest_pct_rows(FakeRepo(), "/data/a")
    by = {}
    for sym, dt, _c, _p, rn in got:
        by.setdefault(sym, {})[rn] = dt
    assert by["000002"][1] == D[3] < D[4]
    assert "000003" not in by
    assert by["000004"] == {1: D[4]}


def test_shared_rows_equal_old_sql_outputs():
    repo = FakeRepo()
    got = rotation._latest_pct_rows(repo, "/data/a")
    old_sectors = repo.con.execute(OLD_SECTORS).fetchall()
    old_rotation = repo.con.execute(OLD_ROTATION).fetchall()
    old_detail = repo.con.execute(OLD_DETAIL, ["000001", "000002", "000003"]).fetchall()

    assert _norm((r[0], r[3]) for r in got if r[4] == 1) == _norm(old_sectors)
    assert _norm(r[:4] for r in got) == _norm(old_rotation)
    want = {"000001", "000002", "000003"}
    assert _norm((r[0], r[3], r[2]) for r in got if r[4] == 1 and r[0] in want) == _norm(old_detail)
    assert old_sectors and old_rotation and old_detail


def test_second_call_hits_cache_and_returns_tuple():
    repo = FakeRepo()
    a = rotation._latest_pct_rows(repo, "/data/a")
    b = rotation._latest_pct_rows(repo, "/data/a")
    assert repo.calls == 1
    assert isinstance(a, tuple) and a is b


def test_expired_entry_is_recomputed():
    repo = FakeRepo()
    rotation._latest_pct_rows(repo, "/data/a")
    r, k, ts, rows = rotation._latest_entry
    rotation._latest_entry = (r, k, ts - rotation._CACHE_TTL - 1, rows)
    rotation._latest_pct_rows(repo, "/data/a")
    assert repo.calls == 2


def test_different_repo_or_data_dir_do_not_share():
    r1, r2 = FakeRepo(), FakeRepo()
    rotation._latest_pct_rows(r1, "/data/a")
    rotation._latest_pct_rows(r2, "/data/a")
    assert (r1.calls, r2.calls) == (1, 1)
    rotation._latest_pct_rows(r2, "/data/b")
    assert r2.calls == 2


def test_failure_is_raised_and_not_cached():
    repo = FakeRepo(fail=True)
    with pytest.raises(RuntimeError):
        rotation._latest_pct_rows(repo, "/data/a")
    assert rotation._latest_entry is None
    repo.fail = False
    assert rotation._latest_pct_rows(repo, "/data/a")
    rotation._latest_pct_rows(repo, "/data/a")
    assert repo.calls == 2


def test_empty_result_is_not_cached():
    repo = SimpleNamespace(calls=0)

    def _empty(_sql, _params=None):
        repo.calls += 1
        return []
    repo.execute_all = _empty
    assert rotation._latest_pct_rows(repo, "/data/a") == ()
    assert rotation._latest_pct_rows(repo, "/data/a") == ()
    assert repo.calls == 2 and rotation._latest_entry is None


def test_old_failure_semantics_preserved():
    """失败时各调用方保持旧语义: 轮动/板块排行回"日K数据不足"(不抛), 不缓存。"""
    repo = FakeRepo(fail=True)
    assert rotation.detect_rotation.__module__ == "app.services.rotation"
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp())
    for folder, col in (("ext_hy_ths", "所属行业"), ("ext_gn_ths", "概念")):
        (d / "ext_data" / folder).mkdir(parents=True)
        pl.DataFrame({"code": ["000001"], col: ["银行-城商行"]}).write_parquet(
            d / "ext_data" / folder / "p.parquet")
    r = rotation.detect_rotation(repo, d)
    assert r["available"] is False and "日K数据不足" in r["hint"]
    s = rotation.sector_ranking(repo, d, "industry")
    assert s["available"] is False and s["hint"] == "日K数据不足"
    assert rotation._latest_entry is None


def _run_threads(n, fn):
    barrier = threading.Barrier(n)
    out, errs = [None] * n, [None] * n

    def _w(i):
        barrier.wait()
        try:
            out[i] = fn()
        except Exception as e:
            errs[i] = e
    ts = [threading.Thread(target=_w, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join(timeout=10) for t in ts]
    assert not any(t.is_alive() for t in ts), "线程未结束(疑似死锁)"
    return out, errs


def test_concurrent_cold_start_queries_once():
    repo = FakeRepo(sleep=0.3)
    out, errs = _run_threads(8, lambda: rotation._latest_pct_rows(repo, "/data/a"))
    assert errs == [None] * 8
    assert repo.calls == 1
    assert all(o == out[0] for o in out)


def test_concurrent_failure_degrades_to_one_query_per_request_without_deadlock():
    repo = FakeRepo(sleep=0.05, fail=True)
    _out, errs = _run_threads(6, lambda: rotation._latest_pct_rows(repo, "/data/a"))
    assert all(isinstance(e, RuntimeError) for e in errs)
    assert repo.calls == 6


@pytest.fixture
def client_with_repo(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    from app.main import app
    from app.services import auth as auth_service
    repo = FakeRepo(data_dir=tmp_path)
    app.state.repo = repo
    auth_service.set_password("admin-pw-123456")
    (tmp_path / "ext_data" / "ext_hy_ths").mkdir(parents=True)

    pl.DataFrame({"code": ["000001", "000002", "000004"],
                  "所属行业": ["银行-城商行", "银行-城商行", "银行-股份行"]}
                 ).write_parquet(tmp_path / "ext_data" / "ext_hy_ths" / "p.parquet")
    return TestClient(app), repo, tmp_path


def test_sector_ranking_values(client_with_repo):

    _c, repo, d = client_with_repo
    r = rotation.sector_ranking(repo, d, "industry")
    assert r["available"] is True
    assert r["top"] == [{"sector": "银行", "chg": 8.18, "count": 3},
                        {"sector": "城商行", "chg": 7.27, "count": 2}]
    assert [x["sector"] for x in r["bottom"]] == ["城商行", "银行"]


def test_sector_detail_values_and_columns(client_with_repo):
    c, _repo, _d = client_with_repo
    res = c.get("/api/quant/sector_detail?kind=industry&sector=银行")
    assert res.status_code == 200
    stocks = {s["symbol"]: s for s in res.json()["stocks"]}
    assert set(stocks) == {"000001", "000002", "000004"}
    assert (stocks["000001"]["chg"], stocks["000001"]["close"]) == (10.0, 12.1)
    assert (stocks["000002"]["chg"], stocks["000002"]["close"]) == (4.55, 23.0)
    assert (stocks["000004"]["chg"], stocks["000004"]["close"]) == (10.0, 8.8)
    assert res.json()["stocks"][-1]["symbol"] == "000002"


def test_detect_rotation_dates_and_availability(client_with_repo):
    _c, repo, d = client_with_repo
    r = rotation.detect_rotation(repo, d)
    assert r["available"] is True
    assert (r["as_of"], r["prev_date"], r["industries"]) == ("2026-09-25", "2026-09-24", 1)


def test_three_endpoints_share_one_kline_query(client_with_repo):
    """首屏三个接口(轮动 + 行业榜 + 成分股)只触发一次窗口 SQL(名称查询不计入)。"""
    c, repo, d = client_with_repo
    seen = []
    orig = repo.execute_all
    repo.execute_all = lambda sql, params=None: (seen.append(sql), orig(sql, params))[1]
    rotation.detect_rotation(repo, d)
    rotation.sector_ranking(repo, d, "industry")
    assert c.get("/api/quant/sector_detail?kind=industry&sector=银行").status_code == 200
    assert sum("LAG(close)" in s for s in seen) == 1


def test_sector_detail_only_returns_that_sectors_members(client_with_repo):

    c, _repo, _d = client_with_repo
    res = c.get("/api/quant/sector_detail?kind=industry&sector=城商行")
    assert res.status_code == 200
    assert {s["symbol"] for s in res.json()["stocks"]} == {"000001", "000002"}
    assert res.json()["count"] == 2


def test_detect_rotation_inflow_outflow_values(tmp_path):
    """两个行业排名互换: 手算 A(D4 +10.00 → D5 -4.55)、B(D4 0.00 → D5 +10.00)。"""
    (tmp_path / "ext_data" / "ext_hy_ths").mkdir(parents=True)
    pl.DataFrame({"code": ["000010", "000020"], "所属行业": ["A-甲", "B-乙"]}).write_parquet(
        tmp_path / "ext_data" / "ext_hy_ths" / "p.parquet")
    kline = pl.DataFrame(
        [("000010", D[2], 10.0), ("000010", D[3], 11.0), ("000010", D[4], 10.5),
         ("000020", D[2], 10.0), ("000020", D[3], 10.0), ("000020", D[4], 11.0)],
        schema=["symbol", "date", "close"], orient="row")
    r = rotation.detect_rotation(FakeRepo(data_dir=tmp_path, kline=kline), tmp_path)
    assert r["available"] is True and (r["as_of"], r["prev_date"]) == ("2026-09-25", "2026-09-24")
    assert r["inflow"] == [{"industry": "B", "chg_today": 10.0, "chg_prev": 0.0,
                            "rank_today": 1, "rank_prev": 2, "rank_delta": 1, "count": 1}]
    assert r["outflow"] == [{"industry": "A", "chg_today": -4.55, "chg_prev": 10.0,
                             "rank_today": 2, "rank_prev": 1, "rank_delta": -1, "count": 1}]
    assert (r["shifts"][0]["from"], r["shifts"][0]["to"]) == ("A", "B")
