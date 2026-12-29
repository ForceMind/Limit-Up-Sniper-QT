"""Admin API tests for stored intraday model scores."""
from __future__ import annotations

import types
from datetime import date

import pytest
from fastapi import HTTPException

from app.api.qtadmin import nn_live_scores, nn_live_scores_times
from app.services.bar_nn_server import save_live_score_snapshot
from app.services.quant_models import Genome, ModelStore, QuantModel


def _fake_request(tmp_path):
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=str(tmp_path)))
    state = types.SimpleNamespace(repo=repo)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state))


def _make_model(tmp_path, mid="m_live1"):
    m = QuantModel(id=mid, name="实时打分测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running")
    ModelStore(str(tmp_path)).save(m)


def test_model_id_rejected_with_400(tmp_path):
    """Reject model IDs at network-scoped score endpoints."""
    with pytest.raises(HTTPException) as e:
        nn_live_scores_times(_fake_request(tmp_path), network_id="m_nope")
    assert e.value.status_code == 400
    assert "network_id" in str(e.value.detail)


def test_empty_network_id_rejected(tmp_path):
    with pytest.raises(HTTPException) as e:
        nn_live_scores_times(_fake_request(tmp_path), network_id="")
    assert e.value.status_code == 400


def test_valid_network_without_data_returns_no_data_not_error(tmp_path):
    """形状合法但没数据 → 如实回 no_data, 不是 404。

    "参数不对"和"这天没有数据"是两件事, 用同一个错误码冒充会让排查时分不清 ——
    尤其历史回溯场景(选了一个还没有快照的日期)本来就该是正常的空态。
    """
    r = nn_live_scores(_fake_request(tmp_path), network_id="net_whatever",
                       date="2026-08-04", time="", q="", limit=100, offset=0)
    assert r["status"] == "no_data"


def test_times_and_pagination(tmp_path):
    _make_model(tmp_path)
    frame = {f"{i:06d}.SZ": (0.001 * i, 10.0, True) for i in range(120)}
    save_live_score_snapshot(str(tmp_path), "2026-08-04", "0950", "net_live1", frame)
    save_live_score_snapshot(str(tmp_path), "2026-08-04", "1005", "net_live1", frame)

    times = nn_live_scores_times(_fake_request(tmp_path), network_id="net_live1", date="2026-08-04")
    assert times["times"] == ["0950", "1005"]

    r = nn_live_scores(_fake_request(tmp_path), network_id="net_live1", date="2026-08-04",
                       time="", q="", limit=100, offset=0)
    assert r["time"] == "1005"
    assert r["total"] == 120
    assert len(r["items"]) == 100

    r2 = nn_live_scores(_fake_request(tmp_path), network_id="net_live1", date="2026-08-04",
                        time="", q="", limit=100, offset=100)
    assert len(r2["items"]) == 20

    r3 = nn_live_scores(_fake_request(tmp_path), network_id="net_live1", date="2026-08-04",
                        time="0950", q="000050", limit=100, offset=0)
    assert r3["time"] == "0950"
    assert len(r3["items"]) == 1 and r3["items"][0]["symbol"] == "000050.SZ"


def test_no_data_status_defaults_to_today(tmp_path):
    _make_model(tmp_path)
    r = nn_live_scores(_fake_request(tmp_path), network_id="net_live1", date="",
                       time="", q="", limit=100, offset=0)
    assert r["status"] == "no_data"
    times = nn_live_scores_times(_fake_request(tmp_path), network_id="net_live1", date="")
    assert times["day"] == date.today().isoformat()


def test_scores_rows_carry_stock_name(tmp_path, monkeypatch):
    '①"只显示股票代码, 没有名称"'
    from app.api import qtadmin as qa
    _make_model(tmp_path, "m_nm")
    save_live_score_snapshot(str(tmp_path), "2026-08-04", "1000", "net_nm",
                             {"SZ.000001": (0.9, 10.0, True)})
    monkeypatch.setattr(qa, "_data_dir", lambda _r: tmp_path)
    monkeypatch.setattr("app.services.stock_names.resolve_stock_names",
                        lambda _repo, codes: {"000001": "平安银行"})
    r = nn_live_scores(_fake_request(tmp_path), network_id="net_nm", date="2026-08-04",
                       time="", q="", limit=100, offset=0)
    assert r["items"][0]["name"] == "平安银行"


def test_timeline_route_returns_frames_with_names(tmp_path, monkeypatch):
    """③时间轴回溯路由: 逐截面聚合 + top 榜带股票名。"""
    from app.api import qtadmin as qa
    _make_model(tmp_path, "m_tlr")
    for hhmm in ("0945", "1000"):
        save_live_score_snapshot(str(tmp_path), "2026-08-04", hhmm, "net_tlr",
                                 {f"SZ.{i:06d}": (0.01 * i, 10.0, True) for i in range(30)})
    monkeypatch.setattr(qa, "_data_dir", lambda _r: tmp_path)
    monkeypatch.setattr("app.services.stock_names.resolve_stock_names",
                        lambda _repo, codes: {c: f"名{c}" for c in codes})
    r = qa.nn_live_scores_timeline(_fake_request(tmp_path), network_id="net_tlr",
                                   date="2026-08-04", top_n=5)
    assert r["status"] == "ok"
    assert r["times"] == ["0945", "1000"]
    assert len(r["frames"][0]["top"]) == 5
    assert r["frames"][0]["top"][0]["name"].startswith("名")
    assert "median" in r["frames"][0]
