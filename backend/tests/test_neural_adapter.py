"""Model management works with sample records and an explicitly enabled provider."""
from __future__ import annotations

import json
import sys
from datetime import date
from types import ModuleType

import pytest

from app.services import artifact_store, bar_nn_server, gbdt_model, nn_resolver, quant_evolution
from app.services.bar_nn_neurons import export_neurons
from app.services.model_artifacts import BAR_NN_WEIGHTS
from app.services.model_params import ParamUpdateError, update_model_params
from app.services.quant_models import Genome, ModelStore, QuantModel


def _external_model(tmp_path, *, bind=True):
    store = ModelStore(tmp_path)
    model = QuantModel(
        id="m_sample", name="样例模型", source="test", status="running",
        initial_capital=20_000,
        genome=Genome(strategy_id="sample_model", params={"engine": "external_rebalance"}),
    )
    if bind:
        digest = artifact_store.put(tmp_path, b"synthetic provider asset")
        model.artifact_digests = {BAR_NN_WEIGHTS: digest}
    return store, store.save(model)


@pytest.fixture
def provider(monkeypatch):
    name = "qt_sample_provider"
    package = ModuleType(name)
    package.__path__ = []
    monkeypatch.setitem(sys.modules, name, package)

    def register(component, **exports):
        module = ModuleType(f"{name}.{component}")
        for key, value in exports.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, module.__name__, module)

    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", name)
    return register


def test_model_queries_work_when_provider_is_unconfigured(tmp_path):
    store, model = _external_model(tmp_path)
    assert bar_nn_server.run_daily_scoring(tmp_path, store)["status"] == "unavailable"
    assert export_neurons(tmp_path, store)["status"] == "unavailable"
    assert bar_nn_server.run_live_scoring_snapshot(tmp_path, store)["status"] == "unavailable"
    networks = bar_nn_server.list_nn_networks(tmp_path, store)
    assert len(networks) == 1 and networks[0]["model_ids"] == [model.id]
    assert networks[0]["network_id"] == f"net_{model.artifact_digests[BAR_NN_WEIGHTS][:10]}"


def test_sample_provider_publishes_score_artifacts(tmp_path, provider):
    store, model = _external_model(tmp_path)

    def run(data_dir, model_store, repo, depth_service):
        assert model_store is store
        assert repo == "sample market" and depth_service == "sample depth"
        provider_scores = {"SH.600010": (0.75, 10.5, True), "SH.600011": (0.2, 11.0, True)}
        return bar_nn_server.save_live_score_snapshot(
            data_dir, "2026-01-05", "1000", model.id, provider_scores,
            ema={"SH.600010": 0.7}, rising={"SH.600010": True},
        )

    provider("bar_nn_server", run_daily_scoring=run)
    result = bar_nn_server.run_daily_scoring(tmp_path, store, "sample market", "sample depth")
    assert result["status"] == "ok"
    timeline = bar_nn_server.live_scores_timeline(tmp_path, model.id, "2026-01-05")
    frame, = timeline["frames"]
    first, second = frame["top"]
    assert frame["rising_count"] == 1
    assert first["raw_score"] == 0.75 and first["rising"] is True
    assert second["ema_score"] is None and second["rising"] is None
    snapshot = bar_nn_server.load_live_scores(tmp_path, model.id, "2026-01-05", "1000")
    assert snapshot["status"] == "ok" and snapshot["df"].height == 2


def test_sample_provider_receives_training_and_explanation_requests(provider):
    calls = []
    sample_model = object()

    def load(model_id, artifact):
        calls.append(("load", model_id, artifact))
        return sample_model

    def evolve(**kwargs):
        calls.append(("train", kwargs))
        return {"created": [], "summary": {"provider": "synthetic"}}

    provider("gbdt_model", load_cached=load)
    provider("quant_evolution", evolve=evolve)
    assert gbdt_model.load_cached("example", {"kind": "synthetic"}) is sample_model
    result = quant_evolution.evolve(
        store=None, strategy_engine=None, backtest_service=None,
        start=date(2026, 1, 1), end=date(2026, 1, 31), generations=2,
    )
    assert result["summary"]["provider"] == "synthetic"
    assert calls[0] == ("load", "example", {"kind": "synthetic"})
    assert calls[1][1]["generations"] == 2 and "seed" not in calls[1][1]
    with pytest.raises(nn_resolver.PrivateModelUnavailable, match="build_feature_dict"):
        gbdt_model.build_feature_dict({}, 0, {}, None)


def test_explicit_model_parameters_round_trip_without_provider(tmp_path):
    store, model = _external_model(tmp_path, bind=False)
    result = update_model_params(store, model.id, {"in_rank": 2, "out_rank": 4})
    assert result["before"] == {"in_rank": None, "out_rank": None}
    assert result["after"] == {"in_rank": 2, "out_rank": 4}
    with pytest.raises(ParamUpdateError):
        update_model_params(store, model.id, {"out_rank": 1})
    assert store.get(model.id).genome.params["out_rank"] == 4


def test_public_state_import_preserves_both_payloads_and_rejects_invalid_values(tmp_path):
    assert bar_nn_server.save_ema_state(tmp_path, {"ema": {}, "hold": {}})["holds"] == {}
    path = tmp_path / "barnn" / "ema_state.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"ema": {}, "hold": {}, "last_day": ""}
    state = {"ema": {"SH.600010": 0.5}, "holds": {"m_sample": {"SH.600010": 10.0}},
             "ema_by_digest": {"sample": {"SH.600010": 0.6}}, "last_day": "2026-01-05"}
    assert bar_nn_server.save_ema_state(tmp_path, state)["holds"] == {"m_sample": 1}
    assert json.loads(path.read_text(encoding="utf-8")) == state
    before = path.read_bytes()
    for value in (float("nan"), float("inf"), True, 10**400):
        with pytest.raises(ValueError):
            bar_nn_server.save_ema_state(tmp_path, {"ema": {"SH.600010": value}, "hold": {}})
        assert path.read_bytes() == before
