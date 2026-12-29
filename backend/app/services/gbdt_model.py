"""Call the installed model provider for GBDT scoring and explanation."""
from __future__ import annotations

from typing import Any, Protocol

from app.services.nn_resolver import private_model_callable


class GBDTModel(Protocol):
    threshold: float

    def score(self, feat: dict[str, Any]) -> float: ...

    def decide(self, feat: dict[str, Any]) -> bool: ...

    def explain(self, feat: dict[str, Any]) -> dict[str, Any]: ...


def load_cached(model_id: str, artifact: dict[str, Any]) -> GBDTModel:
    return private_model_callable("gbdt_model", "load_cached")(model_id, artifact)


def build_feature_dict(b: dict, i: int, sig: dict, enriched: dict | None) -> dict[str, Any]:
    return private_model_callable("gbdt_model", "build_feature_dict")(b, i, sig, enriched)
