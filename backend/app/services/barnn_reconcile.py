"""Archive coverage checks and optional model archive scheduling."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from app.services import bar_nn_archive as arc
from app.services.nn_resolver import private_model_callable, private_models_enabled


def register_job(scheduler, repo, has_model) -> None:
    if private_models_enabled():
        private_model_callable("barnn_reconcile", "register_job")(scheduler, repo, has_model)


def pending_days(bdir: Path, is_trading_day, today: date | None = None, need: int = arc.RECONCILE_DAYS) -> dict:
    miss = arc.missing_days(bdir, need, is_trading_day, today)
    win = arc.recent_trading_days(need, is_trading_day, today)
    cov = arc.low_coverage_days(bdir, [d for d in win if d not in miss])
    low = {date.fromisoformat(x["day"]) for x in cov["low"]}
    return {"days": sorted(set(miss) | low, reverse=True), "missing": miss,
            "low": cov["low"], "unknown": cov["unknown"]}
