from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app
    app.state.repo = KlineRepository(DataStore(tmp_path))

    from app.services import auth as auth_service
    auth_service.set_password("admin-pw-123456")
    return TestClient(app)


def _boom(*_a, **_k):
    raise RuntimeError("内部细节 xyz")


def _assert_503(res, reason: str) -> None:
    assert res.status_code == 503, res.text
    detail = res.json()["detail"]
    assert detail == reason
    assert "xyz" not in detail


def test_market_lists_503_when_overview_fails(client, monkeypatch):
    monkeypatch.setattr("app.api.overview.market_overview", _boom)
    _assert_503(client.get("/api/quant/market_lists"), "行情榜单聚合失败, 请稍后重试")


def test_market_lists_empty_overview_still_200(client, monkeypatch):
    monkeypatch.setattr("app.api.overview.market_overview", lambda *_a, **_k: {})
    res = client.get("/api/quant/market_lists")
    assert res.status_code == 200
    assert res.json()["top_gainers"] == []


@pytest.fixture
def fresh_divergence_cache(monkeypatch):
    from app.services import divergence
    monkeypatch.setitem(divergence._cache, "data", None)
    monkeypatch.setitem(divergence._cache, "ts", 0.0)


def test_divergence_503_when_query_fails(client, monkeypatch, fresh_divergence_cache):
    monkeypatch.setattr(client.app.state.repo, "execute_all", _boom)
    _assert_503(client.get("/api/quant/divergence"), "资金背离查询失败, 请稍后重试")
    from app.services import divergence
    assert divergence._cache["data"] is None


def test_divergence_no_rows_still_200_with_days(client, monkeypatch, fresh_divergence_cache):
    monkeypatch.setattr(client.app.state.repo, "execute_all", lambda *_a, **_k: [])
    res = client.get("/api/quant/divergence?days=5")
    assert res.status_code == 200
    assert res.json() == {"up": [], "down": [], "median_ret": None, "days": 5}


def _industry_dir(tmp_path):
    d = tmp_path / "ext_data" / "ext_hy_ths"
    d.mkdir(parents=True)
    return d


def test_sector_detail_unsynced_still_200_with_hint(client):
    res = client.get("/api/quant/sector_detail?kind=industry&sector=银行")
    assert res.status_code == 200
    assert res.json()["available"] is False
    assert res.json()["hint"] == "板块表未同步"


def test_sector_detail_503_when_sector_table_unreadable(client, tmp_path):
    (_industry_dir(tmp_path) / "hy.parquet").write_bytes(b"not a parquet file")
    _assert_503(client.get("/api/quant/sector_detail?kind=industry&sector=银行"),
                "板块表读取失败, 请稍后重试")


def test_sector_detail_503_when_quote_query_fails(client, tmp_path, monkeypatch):
    pl.DataFrame({"code": ["000001"], "所属行业": ["银行-股份行"]}).write_parquet(
        _industry_dir(tmp_path) / "hy.parquet")
    monkeypatch.setattr(client.app.state.repo, "execute_all", _boom)
    _assert_503(client.get("/api/quant/sector_detail?kind=industry&sector=银行"),
                "板块成分股行情查询失败, 请稍后重试")


def test_sector_detail_other_callers_keep_lenient_read(tmp_path):
    """_sector_map 默认仍把读坏当空表(板块排行/轮动等调用方行为不变)。"""
    from app.services.rotation import _sector_map
    (_industry_dir(tmp_path) / "hy.parquet").write_bytes(b"not a parquet file")
    assert _sector_map(tmp_path, "industry").is_empty()

    with pytest.raises(pl.exceptions.ComputeError):
        _sector_map(tmp_path, "industry", strict=True)


class _Repo:
    def __init__(self, get_minute):
        self.get_minute = get_minute

    def latest_minute_date(self, _code):
        return date(2026, 9, 22)


class _Provider:
    def __init__(self, get_minute):
        self.get_minute = get_minute


def _call_minute(repo):
    from app.api.user_bff.market import quant_stock_minute
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(repo=repo)))
    return quant_stock_minute(req, code="000001", date_s="2026-09-22")


def _provider(monkeypatch, get_minute):
    monkeypatch.setattr("app.data_providers.registry.get_provider",
                        lambda *_a, **_k: _Provider(get_minute))


def test_stock_minute_503_when_local_and_live_both_fail(monkeypatch):
    _provider(monkeypatch, _boom)
    with pytest.raises(HTTPException) as ei:
        _call_minute(_Repo(_boom))
    assert ei.value.status_code == 503
    assert ei.value.detail == "分钟K读取失败, 请稍后重试"


def test_stock_minute_503_when_local_empty_and_live_fails(monkeypatch):
    _provider(monkeypatch, _boom)
    with pytest.raises(HTTPException) as ei:
        _call_minute(_Repo(lambda *_a, **_k: pl.DataFrame()))
    assert ei.value.status_code == 503


def test_stock_minute_503_when_local_fails_and_live_empty(monkeypatch):
    """本地读失败时, 实时"正常返回空"也证明不了这天没有分钟K —— 仍是失败。"""
    _provider(monkeypatch, lambda *_a, **_k: pl.DataFrame())
    with pytest.raises(HTTPException) as ei:
        _call_minute(_Repo(_boom))
    assert ei.value.status_code == 503


def test_stock_minute_truly_empty_still_200(monkeypatch):
    _provider(monkeypatch, lambda *_a, **_k: pl.DataFrame())
    out = _call_minute(_Repo(lambda *_a, **_k: pl.DataFrame()))
    assert out == {"code": "000001", "date": "2026-09-22", "rows": []}


def test_stock_minute_local_fails_but_live_ok_returns_rows(monkeypatch):
    live = pl.DataFrame({"datetime": ["2026-09-22 09:35:00"], "open": [10.0], "high": [10.2],
                         "low": [9.9], "close": [10.1]})
    _provider(monkeypatch, lambda *_a, **_k: live)
    out = _call_minute(_Repo(_boom))
    assert [r["t"] for r in out["rows"]] == ["09:35"]


def test_fetch_minute_single_default_still_lenient(monkeypatch):
    """指数/基金/管理端等其它调用方不传 strict, 行为不变: 拉取失败回空表。"""
    from app.services import kline_sync
    _provider(monkeypatch, _boom)
    assert kline_sync.fetch_minute_single("000001", date(2026, 9, 22)).is_empty()


def _call(fn_name, **kwargs):
    from app.api.user_bff import market
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir="/nonexistent")))))
    return getattr(market, fn_name)(req, **kwargs)


def _assert_http_503(exc_info, reason):
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == reason


def test_ladder_503_instead_of_error_field(monkeypatch):
    monkeypatch.setattr("app.api.screener.limit_ladder", _boom)
    with pytest.raises(HTTPException) as ei:
        _call("quant_ladder", direction="up")
    _assert_http_503(ei, "连板梯队读取失败, 请稍后重试")


def test_lhb_review_503_instead_of_error_field(monkeypatch):
    import asyncio

    async def _aboom(*_a, **_k):
        raise RuntimeError("内部细节 xyz")
    monkeypatch.setattr("app.services.lhb_review.generate_lhb_review", _aboom)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(_call("quant_lhb_review", as_of=""))
    _assert_http_503(ei, "龙虎榜复盘生成失败, 请稍后重试")


def test_seat_profiles_503_and_failure_not_cached(monkeypatch):
    from app.api.user_bff import market
    monkeypatch.setitem(market._SEAT_PROFILE_CACHE, "data", None)
    monkeypatch.setattr("app.services.seat_profile.build_profiles", _boom)
    with pytest.raises(HTTPException) as ei:
        _call("quant_seat_profiles")
    _assert_http_503(ei, "游资画像计算失败, 请稍后重试")
    assert market._SEAT_PROFILE_CACHE["data"] is None


def test_lhb_seats_503_instead_of_error_field(monkeypatch):
    monkeypatch.setattr("app.services.lhb_sync.fetch_lhb_seats", _boom)
    with pytest.raises(HTTPException) as ei:
        _call("quant_lhb_seats", code="000001", trade_date="2026-09-22")
    _assert_http_503(ei, "席位明细读取失败, 请稍后重试")
