"""Activation export for an installed model provider."""
from pathlib import Path

from app.services.bar_nn_server import external_models, scoring_preflight
from app.services.model_artifacts import BAR_NN_WEIGHTS
from app.services.nn_resolver import private_model_result


def export_neurons(data_dir, store=None) -> dict:
    if store is None:
        if not (Path(data_dir) / BAR_NN_WEIGHTS).is_file():
            return {"status": "no_weights"}
    else:
        missing = scoring_preflight(data_dir, external_models(store, trading_only=True))
        if missing:
            return {"status": "no_weights"} if missing["status"] == "no_models" else missing
    return private_model_result("bar_nn_neurons", "export_neurons", data_dir, store)
