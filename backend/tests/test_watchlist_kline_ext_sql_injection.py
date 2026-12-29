from __future__ import annotations

import types

import duckdb
import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import kline as kline_api
from app.api import screener as screener_api
from app.api import watchlist as watchlist_api
from app.services import watchlist


@pytest.fixture
def kline_repo(tmp_path):
    db = duckdb.connect(":memory:")
    db.execute("CREATE TABLE canary(x INTEGER)")
    db.execute("INSERT INTO canary VALUES (1)")
    db.execute("CREATE TABLE ext_legit(symbol VARCHAR, score DOUBLE)")
    db.execute("INSERT INTO ext_legit VALUES ('600000.SH', 88.5)")

    repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path),
        query_arrow=lambda sql: db.execute(sql).arrow(),
    )
    yield repo, db
    db.close()


def test_kline_attach_ext_malicious_field_name_does_not_drop_canary(kline_repo):
    'payload 是手工验证过、去掉 quote_ident 转义后**确实会真删表**的构造'
    repo, db = kline_repo
    resp = {"stock_info": {}}


    malicious = 'legit.score" FROM ext_legit; DROP TABLE canary; SELECT "score'

    out = kline_api._attach_ext(resp, repo, "600000.SH", malicious)


    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)]
    assert all(v is None for v in out["stock_info"]["ext"].values())


def test_kline_attach_ext_malicious_config_id_does_not_drop_canary(kline_repo):
    repo, db = kline_repo
    resp = {"stock_info": {}}
    malicious = 'legit"; DROP TABLE canary; --.score'

    kline_api._attach_ext(resp, repo, "600000.SH", malicious)

    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)]


def test_kline_attach_ext_legit_query_still_works(kline_repo):
    repo, _db = kline_repo
    resp = {"stock_info": {}}

    out = kline_api._attach_ext(resp, repo, "600000.SH", "legit.score")

    assert out["stock_info"]["ext"] == {"legit__score": 88.5}


@pytest.fixture
def watchlist_client(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    watchlist.add("600000.SH", "")

    db = duckdb.connect(":memory:")
    db.execute("CREATE TABLE canary(x INTEGER)")
    db.execute("INSERT INTO canary VALUES (1)")
    db.execute("CREATE TABLE ext_legit(symbol VARCHAR, score DOUBLE)")
    db.execute("INSERT INTO ext_legit VALUES ('600000.SH', 88.5)")

    enriched = pl.DataFrame({"symbol": ["600000.SH"], "close": [10.0], "change_pct": [1.0]})
    repo = types.SimpleNamespace(
        store=types.SimpleNamespace(db=db, data_dir=tmp_path),
        query_arrow=lambda sql: db.execute(sql).arrow(),
        get_enriched_latest=lambda: (enriched, None),
        get_instruments=lambda: pl.DataFrame(),
    )

    app = FastAPI()
    app.include_router(watchlist_api.router)
    app.state.repo = repo

    yield TestClient(app), db
    db.close()


def test_watchlist_enriched_malicious_ext_columns_does_not_drop_canary(watchlist_client):
    """payload 说明同 kline 那条同名注释——手工验证过去转义后真的会删表的构造。"""
    c, db = watchlist_client


    malicious = 'legit.score" FROM ext_legit; DROP TABLE canary; SELECT "score'

    r = c.get("/api/watchlist/enriched", params={"ext_columns": malicious})

    assert r.status_code == 200, r.text
    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)], (
        "watchlist_enriched 的 ext_columns 让注入的 DROP 语句真的执行了")


def test_watchlist_enriched_malicious_config_id_does_not_drop_canary(watchlist_client):
    c, db = watchlist_client
    malicious = 'legit"; DROP TABLE canary; --.score'

    r = c.get("/api/watchlist/enriched", params={"ext_columns": malicious})

    assert r.status_code == 200, r.text
    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)]


def test_watchlist_enriched_legit_ext_columns_still_works(watchlist_client):
    c, _db = watchlist_client
    r = c.get("/api/watchlist/enriched", params={"ext_columns": "legit.score"})

    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    assert rows and rows[0]["legit__score"] == 88.5


@pytest.fixture
def screener_repo(tmp_path):
    db = duckdb.connect(":memory:")
    db.execute("CREATE TABLE canary(x INTEGER)")
    db.execute("INSERT INTO canary VALUES (1)")
    db.execute("CREATE TABLE ext_legit(symbol VARCHAR, score DOUBLE)")
    db.execute("INSERT INTO ext_legit VALUES ('600000.SH', 88.5)")
    repo = types.SimpleNamespace(
        store=types.SimpleNamespace(db=db, data_dir=tmp_path),
        query_arrow=lambda sql: db.execute(sql).arrow(),
    )
    yield repo, db
    db.close()


def test_screener_load_ext_value_maps_malicious_field_does_not_drop_canary(screener_repo):
    """payload 说明同 kline 那条同名注释——手工验证过去转义后真的会删表的构造。"""
    repo, db = screener_repo


    malicious = 'legit.score" FROM ext_legit; DROP TABLE canary; SELECT "score'

    screener_api._load_ext_value_maps(repo, malicious)

    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)]


def test_screener_load_ext_value_maps_legit_query_still_works(screener_repo):
    repo, _db = screener_repo
    value_maps = screener_api._load_ext_value_maps(repo, "legit.score")

    assert value_maps == {"legit__score": {"600000.SH": 88.5}}
