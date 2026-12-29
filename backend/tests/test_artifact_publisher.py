"""产物统一发布器(架构里程碑首步): 原子发布+guard+manifest。"""
import json

import polars as pl

from app.services.artifact_publisher import (
    non_empty_list,
    not_smaller_than,
    publish_json,
    publish_parquet,
)


def test_publish_parquet_atomic_and_manifest(tmp_path):
    p = tmp_path / "sub" / "d.parquet"
    df = pl.DataFrame({"a": [1, 2, 3]})
    r = publish_parquet(p, df, manifest={"cutoff": "2026-07-27 15:00:00"})
    assert r["status"] == "ok" and r["rows"] == 3 and r["generation_id"]
    assert p.exists() and not list(p.parent.glob("*.tmp"))
    mf = json.loads((tmp_path / "sub" / "d.parquet.manifest.json").read_text(encoding="utf-8"))
    assert mf["rows"] == 3 and mf["cutoff"] == "2026-07-27 15:00:00" and mf["published_at"]


def test_guard_not_smaller_than(tmp_path):

    p = tmp_path / "d.parquet"
    publish_parquet(p, pl.DataFrame({"a": list(range(100))}))
    r = publish_parquet(p, pl.DataFrame({"a": list(range(50))}), guard=not_smaller_than(0.9))
    assert r["status"] == "refused" and "50行" in r["reason"]
    assert pl.read_parquet(p).height == 100
    r2 = publish_parquet(p, pl.DataFrame({"a": list(range(95))}), guard=not_smaller_than(0.9))
    assert r2["status"] == "ok"

    r3 = publish_parquet(tmp_path / "new.parquet", pl.DataFrame({"a": [1]}),
                         guard=not_smaller_than(0.9))
    assert r3["status"] == "ok"


def test_guard_non_empty_list(tmp_path):

    p = tmp_path / "n.json"
    publish_json(p, {"stocks": [{"symbol": "SZ.000001"}], "marker": "good"})
    r = publish_json(p, {"stocks": []}, guard=non_empty_list("stocks"))
    assert r["status"] == "refused"
    assert "good" in p.read_text(encoding="utf-8")
    r2 = publish_json(p, {"stocks": [{"symbol": "SZ.000002"}]}, guard=non_empty_list("stocks"))
    assert r2["status"] == "ok"
    assert "000002" in p.read_text(encoding="utf-8")


def test_publish_json_creates_parent(tmp_path):
    p = tmp_path / "a" / "b" / "c.json"
    assert publish_json(p, {"x": 1})["status"] == "ok"
    assert json.loads(p.read_text(encoding="utf-8"))["x"] == 1


def test_market_state_cache_and_contract(monkeypatch, tmp_path):
    """总闸状态: 单次计算多次读(缓存)+data_status契约+regime交易路径共享缓存。"""
    from app.services import market_state
    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", "test_provider")
    market_state.invalidate()
    calls = {"regime": 0, "exposure": 0}

    def _fake_regime(repo):
        calls["regime"] += 1
        return {"regime": "weak", "median_chg_5d": -0.8, "up_down_ratio_5d": 0.5}

    def _fake_exposure(repo, dd=None):
        calls["exposure"] += 1
        return 0.35, {"index": 1.0, "reference": 1.2, "above": False,
                     "exposure": 0.35, "as_of": "2024-01-10"}
    monkeypatch.setattr("app.services.market_breadth.market_regime", _fake_regime)
    monkeypatch.setattr("app.services.bar_nn_server.market_exposure", _fake_exposure)

    st = market_state.get_state(None, tmp_path)
    assert st["intraday_gate"]["data_status"] == "ready"
    assert st["intraday_gate"]["open_allowed"] is False
    assert "弱市" in st["intraday_gate"]["label"]
    assert st["nn_gate"]["data_status"] == "ready"
    assert st["nn_gate"]["label"] == "降仓至35%"

    market_state.get_state(None, tmp_path)
    assert market_state.regime(None) == "weak"
    assert calls == {"regime": 1, "exposure": 1}


def test_market_state_unknown_not_allowed(monkeypatch, tmp_path):
    """数据不可用→insufficient且open_allowed=None(不得伪装成放行)。"""
    from app.services import market_state
    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", "test_provider")
    market_state.invalidate()
    monkeypatch.setattr("app.services.market_breadth.market_regime",
                        lambda repo: {"regime": "unknown"})
    monkeypatch.setattr("app.services.bar_nn_server.market_exposure",
                        lambda repo, dd=None: (1.0, {"note": "数据不足"}))
    st = market_state.get_state(None, tmp_path)
    assert st["intraday_gate"]["data_status"] == "insufficient"
    assert st["intraday_gate"]["open_allowed"] is None
    assert st["nn_gate"]["data_status"] == "insufficient"
    assert "数据不足" in st["nn_gate"]["label"]
