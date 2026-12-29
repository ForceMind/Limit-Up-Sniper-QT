"""Model parameter and artifact resolution with an optional local implementation."""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import ModuleType

LEGACY = "legacy"
SOURCES = (LEGACY,)
_PRIVATE_PACKAGE_ENV = "QT_PRIVATE_MODELS_PACKAGE"


class PrivateModelUnavailable(RuntimeError):
    """A model operation requires an installed, configured implementation."""


def private_models_enabled() -> bool:
    """Whether the operator explicitly selected a local model package."""
    return bool(os.environ.get(_PRIVATE_PACKAGE_ENV, "").strip())


def private_model_component(name: str) -> ModuleType:
    """Load a component of the installed package selected by the operator."""
    package = os.environ.get(_PRIVATE_PACKAGE_ENV, "").strip()
    if not package:
        raise PrivateModelUnavailable(f"此功能需要本地私有模型组件 {name}")
    if not name.isidentifier() or not all(part.isidentifier() for part in package.split(".")):
        raise PrivateModelUnavailable("私有模型组件配置无效")
    try:
        return import_module(f"{package}.{name}")
    except ImportError as exc:
        raise PrivateModelUnavailable(f"无法加载本地私有模型组件 {name}") from exc


def private_model_callable(name: str, symbol: str) -> Callable:
    operation = getattr(private_model_component(name), symbol, None)
    if not callable(operation):
        raise PrivateModelUnavailable(f"本地模型组件 {name} 缺少接口 {symbol}")
    return operation


def private_model_result(name: str, symbol: str, *args, **kwargs) -> dict:
    try:
        operation = private_model_callable(name, symbol)
        return operation(*args, **kwargs)
    except PrivateModelUnavailable as exc:
        return {"status": "unavailable", "note": str(exc)}


@dataclass(frozen=True, slots=True)
class StrategyParams:
    in_rank: int
    out_rank: int
    buy_gate: str
    budget: float
    position_sizing: str


def default_ranks() -> tuple[int, int]:
    component = private_model_component("bar_nn_server")
    if not hasattr(component, "IN_RANK") or not hasattr(component, "OUT_RANK"):
        raise PrivateModelUnavailable("本地模型组件缺少默认排名参数")
    return int(component.IN_RANK), int(component.OUT_RANK)


def current_source() -> str:
    from app.config import settings
    src = str(getattr(settings, "nn_resolver_source", LEGACY) or LEGACY)
    if src not in SOURCES:
        raise ValueError(f"不支持的模型解析口径 {src!r}")
    return src


def resolve_strategy_params(model, *, source: str = LEGACY) -> StrategyParams:
    if source != LEGACY:
        raise ValueError(f"不支持的模型解析口径 {source!r}")
    return private_model_callable("nn_resolver", "resolve_strategy_params")(model, source=source)


def resolve_weight_digest(model, name: str, *, source: str = LEGACY) -> str:
    if source != LEGACY:
        raise ValueError(f"不支持的模型解析口径 {source!r}")
    from app.services import model_artifacts
    return model_artifacts.digest_of(model, name)


def resolve_weight_path(data_dir, model, name: str, *, source: str = LEGACY) -> Path:
    if source != LEGACY:
        raise ValueError(f"不支持的模型解析口径 {source!r}")
    from app.services import model_artifacts
    return model_artifacts.resolve_path(data_dir, model, name)
