from __future__ import annotations

import types

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-remote-key"


def _build_conn():
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE kline_daily(date VARCHAR, symbol VARCHAR, close DOUBLE)")
    rows = []
    for i in range(30):
        sym = f"{600000 + i:06d}"
        price = 10.0
        for d in [f"2026-01-{n:02d}" for n in range(1, 11)]:
            price *= 1.03
            rows.append((d, sym, round(price, 4)))
    conn.executemany("INSERT INTO kline_daily VALUES (?, ?, ?)", rows)
    return conn


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=(conn := _build_conn()),
        execute_all=lambda sql, params=None: conn.execute(sql, params or []).fetchall())
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _post(env, **body):
    return env.client.post("/api/remote/task",
                           json={"task": "market_regime_history", **body},
                           headers={"X-API-Key": _KEY})


def test_returns_series_with_weak_day_count(env):
    r = _post(env, start="2026-01-05", end="2026-01-10")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["n_days"] == 6
    assert body["weak_days"] == 0
    assert len(body["series"]) == 6
    assert body["series"][0]["date"] == "2026-01-05"


def test_missing_params_400(env):
    assert _post(env, start="2026-01-05").status_code == 400
    assert _post(env, end="2026-01-05").status_code == 400


def test_illegal_date_400(env):
    assert _post(env, start="not-a-date", end="2026-01-10").status_code == 400


def test_start_after_end_400(env):
    assert _post(env, start="2026-01-10", end="2026-01-05").status_code == 400


def test_range_too_long_400(env):
    assert _post(env, start="2026-01-01", end="2026-06-01").status_code == 400


def test_read_only_no_new_files(env):
    before = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    _post(env, start="2026-01-05", end="2026-01-10")
    after = sorted(p.name for p in env.dd.rglob("*") if p.is_file())
    assert before == after
