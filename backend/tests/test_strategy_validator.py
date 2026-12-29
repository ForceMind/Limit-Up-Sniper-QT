"""G2: AI 策略配置多维校验 + 干跑闸。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from app.strategy.engine import StrategyEngine
from app.strategy.strategy_validator import dry_run_check, validate_config

_BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"


def _engine(loader=None) -> StrategyEngine:
    return StrategyEngine(
        enriched_loader=loader or (lambda _d: pl.DataFrame()),
        strategy_dirs=[_BUILTIN_DIR],
    )


def _valid_cfg() -> dict:
    return {
        "name": "均线交叉测试",
        "base_id": "example_ma_golden_cross",
        "params": {"vol_ratio_min": 1.0},
        "basic_filter": {"price_min": 5.0, "exclude_st": True},
        "scoring": {"turnover_rate": 0.6, "change_pct": 0.4},
        "order_by": "score",
        "limit": 30,
        "risk": {"stop_loss": -0.06, "max_hold_days": 5},
    }


def test_valid_config_passes():
    ok, errs = validate_config(_engine(), _valid_cfg())
    assert ok, errs


def test_reject_unknown_base():
    ok, errs = validate_config(_engine(), {"name": "x", "base_id": "does_not_exist"})
    assert not ok and any("base_id" in e for e in errs)


def test_reject_illegal_param_and_out_of_range():
    eng = _engine()
    c = _valid_cfg()
    c["params"] = {"not_a_param": 1, "vol_ratio_min": 999.0}
    ok, errs = validate_config(eng, c)
    assert not ok
    assert any("not_a_param" in e for e in errs)
    assert any("vol_ratio_min" in e and "大于" in e for e in errs)


def test_reject_illegal_basic_filter_and_boards():
    c = _valid_cfg()
    c["basic_filter"] = {"bogus_key": 1, "boards": ["火星板"]}
    ok, errs = validate_config(_engine(), c)
    assert not ok
    assert any("bogus_key" in e for e in errs)
    assert any("boards" in e for e in errs)


def test_reject_scoring_column_not_whitelisted():
    c = _valid_cfg()
    c["scoring"] = {"__evil__": 1.0}
    ok, errs = validate_config(_engine(), c)
    assert not ok and any("scoring" in e for e in errs)


def test_reject_risk_out_of_range():
    c = _valid_cfg()
    c["risk"] = {"stop_loss": 0.5}
    ok, errs = validate_config(_engine(), c)
    assert not ok and any("stop_loss" in e for e in errs)


def _synthetic_df(_as_of) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["A", "B", "C"],
        "signal_ma_golden_5_20": [True, True, False],
        "vol_ratio_5d": [2.0, 3.0, 6.0],
        "close": [10.0, 20.0, 30.0],
        "turnover_rate": [0.08, 0.09, 0.01],
        "change_pct": [0.05, 0.06, 0.005],
        "momentum_5d": [0.1, 0.2, 0.0],
    })


def test_dry_run_passes_when_picks_nonzero():
    eng = _engine(loader=_synthetic_df)
    c = _valid_cfg()
    c["basic_filter"] = {"enabled": False}
    c["params"] = {"vol_ratio_min": 1.0}
    ok, reason, picked = dry_run_check(eng, c, date(2026, 7, 12))
    assert ok, reason
    assert picked == 2


def test_dry_run_rejects_zero_picks():
    eng = _engine(loader=_synthetic_df)
    c = _valid_cfg()
    c["basic_filter"] = {"enabled": False}
    c["params"] = {"vol_ratio_min": 4.0}
    ok, reason, picked = dry_run_check(eng, c, date(2026, 7, 12))
    assert not ok and picked == 0 and "0" in reason


def test_dry_run_cleans_up_temp_registration():
    eng = _engine(loader=_synthetic_df)
    c = _valid_cfg()
    c["basic_filter"] = {"enabled": False}
    dry_run_check(eng, c, date(2026, 7, 12))

    assert not any(str(m.get("id", "")).startswith("__dryrun")
                   for m in eng.list_strategies())


def test_validator_rejects_nan_and_infinity():
    """P2-3(四轮): JSON 合法的 NaN/Infinity 必须被拒(会毒化过滤/评分)。"""
    c = _valid_cfg()
    c["params"] = {"vol_ratio_min": float("nan")}
    ok, errs = validate_config(_engine(), c)
    assert not ok and any("vol_ratio_min" in e for e in errs)
    c2 = _valid_cfg()
    c2["limit"] = float("inf")
    ok2, errs2 = validate_config(_engine(), c2)
    assert not ok2
