"""Network and model IDs identify separate score history."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.bar_nn_server import network_id_of


def _m(mid: str, digests: dict | None = None):
    return SimpleNamespace(id=mid, name=mid, artifact_digests=digests or {})


def test_network_id_never_equals_any_model_id():
    """核心不变量: network_id 绝不能等于组里任何一个真实的 model_id。"""
    models = [_m("m_0203040506"), _m("m_0708090a0b")]
    nid = network_id_of(models, "abcdef0123456789")
    assert nid not in {m.id for m in models}
    assert nid.startswith("net_")


def test_network_id_is_content_addressed():
    """同一份权重 → 同一个 id; 不同权重 → 不同 id(与组里有谁无关)。"""
    a = network_id_of([_m("m_1"), _m("m_2")], "digest_aaaa")
    b = network_id_of([_m("m_9")], "digest_aaaa")
    c = network_id_of([_m("m_1"), _m("m_2")], "digest_bbbb")
    assert a == b, "同一份权重必须得到同一个网络 id(内容寻址的定义)"
    assert a != c, "不同权重必须是不同的网络"


def test_legacy_without_digest_falls_back_with_explicit_marker():
    """存量模型没有 digest ⇒ 回落, 但**必须带 legacy 标记**如实说明没有内容指纹。

    本仓规矩: "静默回退就是撒谎 —— 允许回退, 但必须带来源标记"。
    """
    nid = network_id_of([_m("m_old2"), _m("m_old1")], "")
    assert nid == "net_legacy_m_old1", "回落也要稳定(取排序第一个), 不随入参顺序抖动"
    assert nid.startswith("net_"), "回落分支同样不能与模型 id 撞车"
    assert "legacy" in nid, "没有内容指纹这件事必须在 id 上看得出来"


def test_legacy_id_still_not_a_model_id():
    """回落分支同样不能撞上真实模型 id(这是本次改动的全部意义)。"""
    models = [_m("m_solo")]
    assert network_id_of(models, "") != "m_solo"


def _fake_request(tmp_path):
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=str(tmp_path)))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(repo=repo)))


@pytest.mark.parametrize("bad", ["m_0203040506", "m_anything", "", "0203040506", "net"])
def test_live_endpoints_reject_non_network_ids(tmp_path, bad):
    """网络级接口收到非 net_* 的 id → 400 当场报错, 不能悄悄返回另一类数据。"""
    from fastapi import HTTPException

    from app.api.qtadmin import nn_live_scores_times
    with pytest.raises(HTTPException) as e:
        nn_live_scores_times(_fake_request(tmp_path), network_id=bad)
    assert e.value.status_code == 400


def test_live_endpoint_accepts_network_id_shape(tmp_path):
    """A valid network ID can query history independently of model status."""
    from app.api.qtadmin import nn_live_scores
    r = nn_live_scores(_fake_request(tmp_path), network_id="net_deadbeef01",
                       date="2026-08-04", time="", q="", limit=10, offset=0)
    assert r["status"] == "no_data"


def test_daily_scores_records_actual_scored_at(tmp_path):
    """A published snapshot retains its actual scoring time."""
    from app.services.bar_nn_server import load_daily_scores, save_daily_scores
    frame_raw = {"SZ.000001": (0.5, 10.0, True)}
    frame_m = {"SZ.000001": (0.4, 10.0, True)}
    save_daily_scores(tmp_path, "2026-08-05", "m_x", frame_raw, frame_m)

    res = load_daily_scores(tmp_path, "m_x", "2026-08-05")
    assert res["status"] == "ok"
    assert res["scored_at"], "必须记下实际打分时刻"
    assert len(res["scored_at"]) == 5 and res["scored_at"][2] == ":", res["scored_at"]


def test_daily_scores_without_manifest_reports_empty_not_fabricated(tmp_path):
    """历史快照没有 manifest ⇒ scored_at 空串(页面显示"—"), **不倒推不编造**。"""
    from app.services.artifact_publisher import manifest_path
    from app.services.bar_nn_server import _barnn_scores_dir, load_daily_scores, save_daily_scores
    save_daily_scores(tmp_path, "2026-08-05", "m_y",
                      {"SZ.000001": (0.5, 10.0, True)}, {"SZ.000001": (0.4, 10.0, True)})
    f = _barnn_scores_dir(tmp_path) / "m_y_20260805.parquet"
    manifest_path(f).unlink()

    res = load_daily_scores(tmp_path, "m_y", "2026-08-05")
    assert res["status"] == "ok", "manifest 缺失不该影响主数据"
    assert res["scored_at"] == ""


def test_live_score_days_lists_only_days_with_data(tmp_path):
    """日期选择器的数据源: 只列真有快照的日子, 不给一个选了却空的日期。"""
    from app.services.bar_nn_server import list_live_score_days, save_live_score_snapshot
    frame = {"SZ.000001": (0.5, 10.0, True)}
    save_live_score_snapshot(tmp_path, "2026-08-04", "1000", "net_abc", frame)
    save_live_score_snapshot(tmp_path, "2026-08-04", "1015", "net_abc", frame)
    save_live_score_snapshot(tmp_path, "2026-08-05", "1000", "net_abc", frame)

    got = list_live_score_days(tmp_path, "net_abc")
    assert got == ["2026-08-04", "2026-08-05"], "同一天多个时间点只算一天"

    assert got == sorted(got), "必须升序: 前端按 days[-1] 取最近一个交易日做盘前回落"
    assert list_live_score_days(tmp_path, "net_nothing") == []
