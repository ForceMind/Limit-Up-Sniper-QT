'快照单块取数失败: 该块置 None + 顶层 degraded_blocks 记原因, 不拖垮快照也不编值'
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


@pytest.fixture
def app(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app as fastapi_app
    fastapi_app.state.repo = KlineRepository(DataStore(tmp_path))

    class _NoStrategies:
        def run(self, *a, **k):
            raise RuntimeError("unknown strategy(测试桩)")

        def get(self, *a, **k):
            raise RuntimeError("unknown strategy(测试桩)")

    fastapi_app.state.strategy_engine = _NoStrategies()
    from app.services import front_snapshot
    monkeypatch.setattr(front_snapshot, "_CACHE", {})

    monkeypatch.setattr("app.services.market_snapshot.realtime_breadth", lambda *a, **k: None)
    monkeypatch.setattr("app.services.intraday_signal.read_signals", lambda *a, **k: [])
    return fastapi_app


def _req(app, user=""):
    return SimpleNamespace(app=app, state=SimpleNamespace(frontend_username=user))


def _boom(*_a, **_k):
    raise RuntimeError("内部细节 xyz")


def _blocks(payload):
    return [d["block"] for d in payload["degraded_blocks"]]


def _snapshot(app, as_of=""):
    from app.api.user_bff.snapshot import _snapshot_payload
    return _snapshot_payload(_req(app), as_of)


def _public(app, as_of=""):
    from app.api.user_bff.snapshot import _public_projection
    return _public_projection(_req(app), as_of)


def test_no_failure_no_degraded(app):
    snap = _snapshot(app)
    assert snap["degraded_blocks"] == []
    assert _public(app)["degraded_blocks"] == []


def test_sentiment_failure_is_none_not_fake_neutral(app, monkeypatch):
    monkeypatch.setattr("app.services.market_breadth.market_regime", _boom)
    snap = _snapshot(app)
    assert snap["market_sentiment"] is None
    assert {"block": "market_sentiment", "reason": "市场情绪计算失败"} in snap["degraded_blocks"]
    assert "xyz" not in str(snap["degraded_blocks"])
    pub = _public(app)
    assert pub["market_sentiment"] is None
    assert "market_sentiment" in _blocks(pub)


def test_sentiment_unknown_regime_is_unknown_not_neutral(app, monkeypatch):
    from app.api.user_bff.snapshot import _market_sentiment_payload
    monkeypatch.setattr("app.services.market_breadth.market_regime", lambda *_a, **_k: {"regime": "unknown"})
    out = _market_sentiment_payload(_req(app))
    assert (out["label"], out["score"]) == ("未知", None)
    monkeypatch.setattr("app.services.market_breadth.market_regime",
                        lambda *_a, **_k: {"regime": "strong", "up_down_ratio_5d": 1.5})
    out = _market_sentiment_payload(_req(app))
    assert (out["label"], out["score"], out["up_down_ratio_5d"]) == ("强势", 75, 1.5)


def test_breadth_daily_failure_is_none(app, monkeypatch):
    monkeypatch.setattr("app.services.market_breadth.market_breadth", _boom)
    snap = _snapshot(app)
    assert snap["market_breadth"] is None
    assert "market_breadth" in _blocks(snap)


def test_breadth_no_data_is_empty_not_degraded(app, monkeypatch):
    monkeypatch.setattr("app.services.market_breadth.market_breadth", lambda *_a, **_k: [])
    snap = _snapshot(app)
    assert snap["market_breadth"] == {}
    assert "market_breadth" not in _blocks(snap)


def test_recommendations_failure_marked_in_snapshot_and_503_on_endpoint(app, monkeypatch):
    monkeypatch.setattr("app.services.intraday_signal.read_signals", _boom)
    snap = _snapshot(app)
    assert snap["recommendations"] is None
    assert {"block": "recommendations", "reason": "盘中信号读取失败"} in snap["degraded_blocks"]

    pub = _public(app)
    assert pub["recommendations"]["requires_login"] is True
    assert "recommendations" not in _blocks(pub)
    from app.api.user_bff.analysis import quant_recommendations
    with pytest.raises(HTTPException) as ei:
        quant_recommendations(_req(app), as_of="")
    assert ei.value.status_code == 503


def test_readiness_failure_is_none_not_unfollowed(app, monkeypatch):
    monkeypatch.setattr("app.api.user_bff.snapshot._model_readiness_payload", _boom)
    snap = _snapshot(app)
    assert snap["model_readiness"] is None
    assert "model_readiness" in _blocks(snap)


def test_readiness_payload_raises_when_follow_lookup_fails(app, monkeypatch):
    from app.api.user_bff.snapshot import _model_readiness_payload
    monkeypatch.setattr("app.services.model_runner.user_follow", _boom)
    with pytest.raises(RuntimeError):
        _model_readiness_payload(_req(app, "u1"))
    assert _model_readiness_payload(_req(app, "")) == {}


def test_trading_time_failure_is_none_not_closed(app, monkeypatch):
    monkeypatch.setattr("app.services.trade_calendar.is_trading_time", _boom)
    snap = _snapshot(app)
    assert snap["jobs"]["scheduler"] is None
    assert "jobs" in _blocks(snap)
    assert "jobs" in _blocks(_public(app))


def test_logs_failure_is_none(app, monkeypatch):
    monkeypatch.setattr("app.services.log_buffer.read", _boom)
    snap = _snapshot(app)
    assert snap["logs"] is None
    assert "logs" in _blocks(snap)


def test_history_view_keeps_failed_block_none(app, monkeypatch):
    """失败块在历史视图里不能被 _mark_current 标成"当前值"的 dict(那会像是拿到了数据)。"""
    monkeypatch.setattr("app.services.market_breadth.market_regime", _boom)
    past = (date.today() - timedelta(days=3)).isoformat()
    snap = _snapshot(app, past)
    assert snap["market_sentiment"] is None
    assert "market_sentiment" in _blocks(snap)


def test_cached_degraded_list_is_not_mutated_across_requests(app, monkeypatch):
    monkeypatch.setattr("app.services.market_breadth.market_regime", _boom)
    monkeypatch.setattr("app.services.log_buffer.read", _boom)
    first = _snapshot(app)
    second = _snapshot(app)
    assert sorted(_blocks(first)) == sorted(_blocks(second)) == ["logs", "market_sentiment"]


class _Genome:
    strategy_id = "bar_nn_portfolio"
    holding_days = 1
    max_positions = 5
    stop_loss = 0.0
    params: dict = {}


class _Metrics:
    sharpe = total_return = annual_return = max_drawdown = win_rate = None
    n_trades = dsr = dsr_evaluated = pbo = None


def _model():
    return SimpleNamespace(id="m_t1", name="测试模型", source="", listed=True, listed_at="",
                           initial_capital=1_000_000.0, genome=_Genome(), metrics=_Metrics(),
                           lineage={}, window={}, status="active")


def _with_account(tmp_path):
    (tmp_path / "paper").mkdir(exist_ok=True)
    (tmp_path / "paper" / "model_m_t1.json").write_text('{"positions": {}}', encoding="utf-8")


def test_model_subblocks_ok_have_empty_degraded(app, tmp_path, monkeypatch):
    from app.api.user_bff.snapshot import _model_to_front
    _with_account(tmp_path)
    monkeypatch.setattr("app.api.user_bff.snapshot._portfolio_payload", lambda *_a, **_k: {"positions": []})
    monkeypatch.setattr("app.api.user_bff.snapshot._live_metrics_payload", lambda *_a, **_k: None)
    out = _model_to_front(_model(), tmp_path, _req(app))
    assert out["degraded_blocks"] == []
    assert out["live_metrics"] is None


def test_model_live_metrics_failure_is_marked_not_silent_none(app, tmp_path, monkeypatch):
    from app.api.user_bff.snapshot import _model_to_front
    _with_account(tmp_path)
    monkeypatch.setattr("app.services.live_metrics.compute", _boom)
    out = _model_to_front(_model(), tmp_path, _req(app))
    assert out["live_metrics"] is None
    assert {"block": "live_metrics", "reason": "实盘指标计算失败"} in out["degraded_blocks"]


def test_model_portfolio_failure_is_marked(app, tmp_path, monkeypatch):
    from app.api.user_bff.snapshot import _model_to_front
    _with_account(tmp_path)
    monkeypatch.setattr("app.services.paper_account.PaperAccount", _boom)
    out = _model_to_front(_model(), tmp_path, _req(app))
    assert out["portfolio"] is None
    assert "portfolio" in [d["block"] for d in out["degraded_blocks"]]


def test_model_prices_failure_is_marked_and_rest_still_computed(app, tmp_path, monkeypatch):
    from app.api.user_bff.snapshot import _model_to_front
    (tmp_path / "paper").mkdir(exist_ok=True)
    (tmp_path / "paper" / "model_m_t1.json").write_text("{坏的 json", encoding="utf-8")
    monkeypatch.setattr("app.api.user_bff.snapshot._portfolio_payload", lambda *_a, **_k: {"positions": []})
    monkeypatch.setattr("app.api.user_bff.snapshot._live_metrics_payload", lambda *_a, **_k: None)
    out = _model_to_front(_model(), tmp_path, _req(app))
    assert "prices" in [d["block"] for d in out["degraded_blocks"]]
    assert out["portfolio"] == {"positions": []}


def test_account_risk_rejections_failure_is_none_not_partial(app, monkeypatch):
    from app.api.user_bff.common import _account_payload
    ok = _account_payload(_req(app))
    assert ok["degraded_blocks"] == [] and ok["risk_rejections"] == []
    monkeypatch.setattr("app.services.risk_gateway.read_rejections", _boom)
    bad = _account_payload(_req(app))
    assert bad["risk_rejections"] is None
    assert bad["degraded_blocks"] == [{"block": "risk_rejections", "reason": "风控拒单读取失败"}]


def _listed_model(monkeypatch):
    fake = SimpleNamespace(id="m1", name="测试模型", listed=True, initial_capital=1_000_000.0)
    monkeypatch.setattr("app.services.quant_models.ModelStore.get", lambda self, mid: fake)
    monkeypatch.setattr("app.services.model_runner.recent_actions",
                        lambda *_a, **_k: [{"action_id": "a1", "code": "000001"}])
    monkeypatch.setattr("app.services.stock_names.heal_names", lambda *_a, **_k: None)


def test_model_actions_reversal_filter_ok_has_no_degraded(app, monkeypatch):
    from app.api.user_bff.account import front_model_actions
    _listed_model(monkeypatch)
    out = front_model_actions(_req(app), model_id="m1", limit=30)
    assert out["items"] == [{"action_id": "a1", "code": "000001"}]
    assert out["degraded_blocks"] == []


def test_model_actions_reversal_filter_failure_keeps_list_and_says_so(app, monkeypatch):
    from app.api.user_bff.account import front_model_actions
    _listed_model(monkeypatch)
    monkeypatch.setattr("app.services.paper_account.PaperAccount", _boom)
    out = front_model_actions(_req(app), model_id="m1", limit=30)
    assert out["items"] == [{"action_id": "a1", "code": "000001"}]
    assert out["degraded_blocks"] == [
        {"block": "reversal_filter", "reason": "冲正配对排除失败, 列表可能含已冲正的误卖记录"}]
