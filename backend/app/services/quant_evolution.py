"""Dispatch model evolution to the configured local provider."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from app.services.nn_resolver import private_model_callable
from app.services.quant_models import ModelStore


def evolve(
    *,
    store: ModelStore,
    strategy_engine: Any,
    backtest_service: Any,
    start: date,
    end: date,
    pool: list[str] | None = None,
    generations: int | None = None,
    population_size: int | None = None,
    keep_top: int | None = None,
    seed: int | None = None,
    initial_capital: float | None = None,
    oos_ratio: float | None = None,
    progress_cb: Callable[[dict], None] | None = None,
) -> dict:
    """Run a provider's model search. Omitted values use its defaults."""
    operation = private_model_callable("quant_evolution", "evolve")
    options = {"pool": pool, "generations": generations, "population_size": population_size,
               "keep_top": keep_top, "seed": seed, "initial_capital": initial_capital,
               "oos_ratio": oos_ratio, "progress_cb": progress_cb}
    return operation(
        store=store, strategy_engine=strategy_engine, backtest_service=backtest_service,
        start=start, end=end, **{name: value for name, value in options.items() if value is not None},
    )
