"""G0: AI 策略配置的单一权威 schema —— 从执行代码派生, 校验器与提示词共用。"""
from __future__ import annotations

from pathlib import Path

import polars as pl

from app.strategy.custom_signals import ALLOWED_FIELDS
from app.strategy.engine import StrategyEngine
from app.strategy.strategy_schema import (
    BASIC_FILTER_SCHEMA,
    SCORING_COLUMNS,
    base_strategies,
    build_config_schema,
)

_BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"


def _engine() -> StrategyEngine:

    return StrategyEngine(
        enriched_loader=lambda _d: pl.DataFrame(),
        strategy_dirs=[_BUILTIN_DIR],
    )


def test_base_strategies_are_builtin_only_with_params():
    eng = _engine()
    bases = base_strategies(eng)
    assert bases, "应至少加载到内置策略"
    ids = {b["id"] for b in bases}
    assert ids == {
        "example_ma_golden_cross", "example_macd_golden", "example_boll_breakout",
        "example_oversold_bounce", "example_close_above_ma20", "example_bullish_alignment",
    }
    oversold = next(base for base in bases if base["id"] == "example_oversold_bounce")
    assert {param["id"] for param in oversold["params"]} == {"rsi_max", "vol_ratio_min"}
    assert all(isinstance(base["params"], list) for base in bases)


def test_basic_filter_keys_match_engine_consumption():

    for key in ("price_min", "price_max", "market_cap_min", "amount_min",
                "turnover_min", "turnover_max", "exclude_st"):
        assert key in BASIC_FILTER_SCHEMA, f"basic_filter schema 缺键: {key}"

    for key, spec in BASIC_FILTER_SCHEMA.items():
        assert "type" in spec, f"{key} 缺 type"


def test_scoring_columns_superset_of_allowed_fields():

    assert ALLOWED_FIELDS <= SCORING_COLUMNS
    assert "news_score_norm" in SCORING_COLUMNS


def test_build_config_schema_shape():
    schema = build_config_schema(_engine())
    for key in ("base_strategies", "basic_filter", "boards_enum",
                "risk", "scoring_columns", "order_by_allowed", "limit"):
        assert key in schema, f"权威 schema 缺顶层键: {key}"
    assert isinstance(schema["base_strategies"], list) and schema["base_strategies"]
    assert "score" in schema["order_by_allowed"]
