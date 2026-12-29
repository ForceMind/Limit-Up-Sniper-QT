'快照契约回归(梳理P1#2/#3): 前端在读的字段必须发; 同物不双发'
from __future__ import annotations

from types import SimpleNamespace

from app.api.user_bff import snapshot as compat


def _shim(username=""):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()),
                           state=SimpleNamespace(frontend_username=username))


def test_snapshot_global_no_daily_plan_dup(monkeypatch):
    """glob 不再产 daily_plan 键(同物双发修复)。"""
    monkeypatch.setattr(compat, "_recommendations_payload", lambda r, a: {"items": [1]})
    monkeypatch.setattr(compat, "_news_payload", lambda r, a: {"items": [], "count": 3, "data_date": "2026-07-18"})
    monkeypatch.setattr(compat, "_strategy_models_payload", lambda r: {})
    monkeypatch.setattr(compat, "_market_sentiment_payload", lambda r: {})
    monkeypatch.setattr(compat, "_market_breadth_snapshot", lambda r: {})

    glob = compat._compute_snapshot_global(SimpleNamespace(state=SimpleNamespace()), "")
    assert "daily_plan" not in glob, "daily_plan 与 recommendations 同物, 不得双发"
    assert glob["recommendations"] == {"items": [1]}


def test_model_readiness_unfollowed_and_anonymous(tmp_path, monkeypatch):
    monkeypatch.setattr(compat, "_data_dir", lambda r: tmp_path)

    assert compat._model_readiness_payload(_shim("")) == {}

    r = compat._model_readiness_payload(_shim("alice"))
    assert r["status"] == "" and r["can_trade"] is False
    assert r["next_actions"], "未跟随应给引导动作"


def test_model_readiness_followed_listed(tmp_path, monkeypatch):
    from app.services.model_runner import follow_model
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

    monkeypatch.setattr(compat, "_data_dir", lambda r: tmp_path)
    store = ModelStore(str(tmp_path))
    m = QuantModel(id="m_rdy", name="测试模型", source="evolution",
                   genome=Genome(strategy_id="intraday_news", params={},
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(), listed=True, status="active",
                   initial_capital=30000.0)
    store.save(m)
    follow_model(str(tmp_path), "bob", m, last_prices={})
    r = compat._model_readiness_payload(_shim("bob"))
    assert r["can_trade"] is True
    assert r["status"] in ("ready", "verified")


def test_model_readiness_verified_with_track_record(tmp_path, monkeypatch):
    '回归(field-path 不对称 bug): has_track_record 由 _model_to_front 写在'
    from app.services.model_runner import follow_model
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

    monkeypatch.setattr(compat, "_data_dir", lambda r: tmp_path)
    store = ModelStore(str(tmp_path))
    m = QuantModel(id="m_verified", name="测试模型(有交割)", source="evolution",
                   genome=Genome(strategy_id="intraday_news", params={},
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(), listed=True, status="active",
                   initial_capital=30000.0)
    store.save(m)
    follow_model(str(tmp_path), "carol", m, last_prices={})


    actions_dir = tmp_path / "model_actions"
    actions_dir.mkdir(parents=True, exist_ok=True)
    (actions_dir / f"{m.id}.jsonl").write_text(
        '{"action": "sell", "code": "600000", "date": "2026-08-01"}\n', encoding="utf-8")


    front = compat._model_to_front(m, tmp_path, _shim("carol"))
    assert front["quality"]["has_track_record"] is True
    assert "meta" not in front


    r = compat._model_readiness_payload(_shim("carol"))
    assert r["can_trade"] is True
    assert r["status"] == "verified", "有真实交割记录时必须是 verified, 不能是 ready"
