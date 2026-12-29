"""G1: AI 命名策略实例 —— 存储 + 从 base 烘焙 StrategyDef(复用基座代码, 不写 .py)。"""
from __future__ import annotations

from pathlib import Path

import polars as pl

from app.strategy.engine import StrategyEngine
from app.strategy.strategy_instances import (
    build_instance_def,
    delete_instance,
    list_instances,
    load_instance,
    register_instances,
    save_instance,
)

_BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"


def _engine(extra_loader=None) -> StrategyEngine:
    return StrategyEngine(
        enriched_loader=lambda _d: pl.DataFrame(),
        strategy_dirs=[_BUILTIN_DIR],
        extra_loader=extra_loader,
    )


_INST = {
    "id": "ai_test_cross",
    "name": "示例金叉实例",
    "description": "AI生成测试",
    "base_id": "example_ma_golden_cross",
    "overrides": {
        "params": {"vol_ratio_min": 1.5},
        "basic_filter": {"price_min": 5.0, "price_max": 100.0},
        "scoring": {"change_pct": 1.0},
        "limit": 20,
        "risk": {"stop_loss": -0.05, "max_hold_days": 2},
    },
    "source": "ai",
}


def test_save_load_list_delete_roundtrip(tmp_path):
    save_instance(tmp_path, _INST)
    got = load_instance(tmp_path, "ai_test_cross")
    assert got and got["base_id"] == "example_ma_golden_cross"
    assert [i["id"] for i in list_instances(tmp_path)] == ["ai_test_cross"]
    assert delete_instance(tmp_path, "ai_test_cross") is True
    assert load_instance(tmp_path, "ai_test_cross") is None


def test_build_instance_def_bakes_overrides_and_reuses_base_fns():
    eng = _engine()
    base = eng.get("example_ma_golden_cross")
    d = build_instance_def(base, _INST)

    assert d.meta["id"] == "ai_test_cross"
    assert d.meta["name"] == "示例金叉实例"
    assert d.meta["base_id"] == "example_ma_golden_cross"

    assert d.basic_filter["price_min"] == 5.0
    assert d.meta["limit"] == 20
    assert d.stop_loss == -0.05
    assert d.max_hold_days == 2
    assert callable(d.filter_fn)
    assert d.meta.get("public_example") is None


def test_registered_instance_visible_in_engine_and_survives_reload(tmp_path):
    save_instance(tmp_path, _INST)
    eng = _engine(extra_loader=lambda e: register_instances(e, tmp_path))
    ids = {m["id"] for m in eng.list_strategies()}
    assert "ai_test_cross" in ids
    assert "example_ma_golden_cross" in ids

    eng.reload()
    assert eng.has("ai_test_cross")


def test_baked_params_used_without_explicit_params():
    """烘焙的 params 在无外部传参时生效(实例自包含)。"""
    base = _engine().get("example_ma_golden_cross")
    instance = build_instance_def(base, _INST)
    df = pl.DataFrame({
        "symbol": ["A", "B", "C"],
        "signal_ma_golden_5_20": [True, True, False],
        "vol_ratio_5d": [1.0, 2.0, 3.0],
    })
    assert df.filter(instance.filter_fn(df, None))["symbol"].to_list() == ["B"]
    assert df.filter(instance.filter_fn(df, {"vol_ratio_min": 1.0}))["symbol"].to_list() == ["A", "B"]
