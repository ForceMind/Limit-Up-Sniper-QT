'当日分钟K产物代际'
from __future__ import annotations

import datetime as _datetime_module
import time
from datetime import date as _real_date
from datetime import datetime as _real_datetime

import polars as pl
import pytest

from app.services import bar_nn_live as L
from app.services.artifact_publisher import manifest_path, publish_parquet

FROZEN_NOW = _real_datetime(2026, 7, 29, 10, 31, 0)
FROZEN_TODAY = FROZEN_NOW.date().isoformat()


@pytest.fixture(autouse=True)
def _reset_state():
    L._FETCH_STATE.update(running=False, status="idle", generation=0,
                          generation_id="", error="", finished_at="")
    yield
    L._FETCH_STATE.update(running=False, status="idle", generation=0,
                          generation_id="", error="", finished_at="")


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """冻结本文件用到的两处时钟(见模块 docstring)。"""
    class _FDT(_real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 29, 10, 31, 0)

    class _FD(_real_date):
        @classmethod
        def today(cls):
            return cls(2026, 7, 29)

    monkeypatch.setattr(L, "datetime", _FDT)
    monkeypatch.setattr(_datetime_module, "date", _FD)
    yield


def _bars(day: str, close: float = 10.0, symbols=("SZ.000001", "SZ.000002")) -> pl.DataFrame:
    '造当日分钟K'
    from datetime import timedelta
    now = L.datetime.now()
    if day == now.date().isoformat():

        stamps = [(now - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
                  for m in (30, 20, 10)]
    else:

        stamps = [f"{day} {hm}" for hm in ("09:35:00", "10:00:00", "10:30:00")]
    rows = []
    for s in symbols:
        for ts in stamps:
            rows.append({"symbol": s, "datetime": ts, "open": close,
                         "high": close, "low": close, "close": close, "volume": 1000})
    return pl.DataFrame(rows)


class _Repo:
    """最小 repo 替身: 只需 db.execute(...).fetchall() 给出 symbol 列表。"""

    def __init__(self, symbols):
        self._syms = symbols
        self.db = self

    def execute(self, _sql):
        return self

    def fetchall(self):
        return [(s,) for s in self._syms]

    def execute_all(self, _sql, params=None):
        return self.fetchall()


class _Provider:
    def __init__(self, df_by_round):
        self._rounds = list(df_by_round)
        self.round = -1

    def next_round(self):
        self.round += 1

    def get_minute(self, chunk, _today, _cutoff, _kind, freq="5m"):
        df = self._rounds[self.round]
        if df is None:
            raise RuntimeError("模拟拉取失败")
        return df.filter(pl.col("symbol").is_in(chunk))


def _run_fetch(repo, provider, data_dir) -> dict:
    provider.next_round()
    L.start_fetch_today_min5(repo, provider, data_dir, sleep=lambda _s: None)
    for _ in range(300):
        if not L._FETCH_STATE["running"]:
            break
        time.sleep(0.01)
    assert not L._FETCH_STATE["running"], "抓取线程未结束"
    return dict(L._FETCH_STATE)


def test_publisher_and_consumer_agree_on_manifest_path(tmp_path):
    p = tmp_path / "today_min5.parquet"
    res = publish_parquet(p, _bars("2026-07-29"), manifest={"cutoff": "x"})
    assert res["status"] == "ok" and res["generation_id"]
    mf = manifest_path(p)
    assert mf.exists(), "发布端写的 manifest 必须落在 manifest_path 指向的位置"
    assert mf.name == "today_min5.parquet.manifest.json"

    assert p.with_suffix(".manifest.json") != mf


def test_read_exposes_generation_id(tmp_path):
    today = FROZEN_TODAY
    repo, prov = _Repo(["SZ.000001", "SZ.000002"]), _Provider([_bars(today)])
    st = _run_fetch(repo, prov, tmp_path)
    assert st["status"] == "succeeded" and st["generation_id"]
    out = L.read_today_min5(tmp_path)
    assert out["status"] == "ok"
    assert out["generation_id"] == st["generation_id"], "消费端必须真的读到代际"


def test_failed_fetch_does_not_serve_previous_cross_section(tmp_path):

    today = FROZEN_TODAY
    repo = _Repo(["SZ.000001", "SZ.000002"])
    prov = _Provider([_bars(today, close=10.0), None])

    assert _run_fetch(repo, prov, tmp_path)["status"] == "succeeded"
    first = L.read_today_min5(tmp_path)
    assert first["status"] == "ok"

    st2 = _run_fetch(repo, prov, tmp_path)
    assert st2["status"] == "failed" and st2["error"], "失败必须留下可读原因"
    out = L.read_today_min5(tmp_path)
    assert out["status"] == "stale_failed_fetch", \
        f"本轮失败却返回 {out['status']} —— 旧截面又被当成本轮结果"
    assert out["fetch_error"]


def test_low_coverage_failure_is_visible(tmp_path):
    """覆盖率<80% 拒绝发布时, 状态必须是 failed 而不是静默留旧文件。"""
    today = FROZEN_TODAY
    syms = [f"SZ.{i:06d}" for i in range(100)]
    repo = _Repo(syms)
    prov = _Provider([_bars(today, symbols=syms),
                      _bars(today, symbols=syms[:1])])

    assert _run_fetch(repo, prov, tmp_path)["status"] == "succeeded"
    st2 = _run_fetch(repo, prov, tmp_path)
    assert st2["status"] == "failed" and "覆盖率" in st2["error"]
    assert L.read_today_min5(tmp_path)["status"] == "stale_failed_fetch"


def test_empty_result_failure_is_visible(tmp_path):
    """全市场无数据分支同样要落 failed(原来只 logger.warning 就 return)。"""
    today = FROZEN_TODAY
    repo = _Repo(["SZ.000001"])
    prov = _Provider([_bars(today), _bars(today).clear()])
    assert _run_fetch(repo, prov, tmp_path)["status"] == "succeeded"
    st2 = _run_fetch(repo, prov, tmp_path)
    assert st2["status"] == "failed"
    assert L.read_today_min5(tmp_path)["status"] == "stale_failed_fetch"


def test_generation_mismatch_detected(tmp_path):
    """文件被别的进程覆盖(代际对不上) → 拒绝当本轮结果。"""
    today = FROZEN_TODAY
    repo, prov = _Repo(["SZ.000001"]), _Provider([_bars(today)])
    assert _run_fetch(repo, prov, tmp_path)["status"] == "succeeded"
    assert L.read_today_min5(tmp_path)["status"] == "ok"

    publish_parquet(tmp_path / "today_min5.parquet", _bars(today, close=99.0),
                    manifest={"cutoff": "别的进程"})
    out = L.read_today_min5(tmp_path)
    assert out["status"] == "stale_generation"


def test_scoring_gate_rejects_stale(tmp_path):
    """daily_pipeline._barnn_today_ready 用的就是 status=='ok', 这里钉住闸门语义。"""
    today = FROZEN_TODAY
    repo = _Repo(["SZ.000001"])
    prov = _Provider([_bars(today), None])
    _run_fetch(repo, prov, tmp_path)
    assert L.read_today_min5(tmp_path).get("status") == "ok"
    _run_fetch(repo, prov, tmp_path)
    assert L.read_today_min5(tmp_path).get("status") != "ok", \
        "本轮拉取失败时打分闸门必须关闭, 否则用旧截面调仓且 EMA 污染不可自愈"


def test_fetch_state_reports_diagnosis(tmp_path):
    """运维要能区分'没抓过' / '抓了失败' / '抓成功了'。"""
    assert L.fetch_state()["status"] == "idle"
    repo, prov = _Repo(["SZ.000001"]), _Provider([None])
    _run_fetch(repo, prov, tmp_path)
    s = L.fetch_state()
    assert s["status"] == "failed" and s["error"] and s["finished_at"]
    assert s["generation"] == 1
    assert FROZEN_TODAY in s["finished_at"]
