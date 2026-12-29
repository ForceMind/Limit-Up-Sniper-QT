'哪些模型该走日线 strategy_engine.run'
from __future__ import annotations

import pytest

from app.services.quant_models import (
    Genome,
    ModelMetrics,
    QuantModel,
    is_external_rebalance_model,
    is_intraday_model,
    runs_daily_strategy,
)


def _m(strategy_id="example_ma_golden_cross", params=None):
    return QuantModel(id="m_t", name="t", source="test",
                      genome=Genome(strategy_id=strategy_id, params=params or {}),
                      metrics=ModelMetrics(), initial_capital=100_000.0)


@pytest.mark.parametrize("sid,params", [
    ("bar_nn_portfolio", {}),
    ("whatever", {"engine": "external_rebalance"}),
])
def test_external_rebalance_detected_both_ways(sid, params):
    """两种标识任一命中即判定 —— 与 is_intraday_model 同样的防漏判设计。"""
    m = _m(sid, params)
    assert is_external_rebalance_model(m) is True
    assert runs_daily_strategy(m) is False, "外部调仓模型不该走日线 run(strategy_id 非注册策略)"


def test_intraday_also_excluded():
    m = _m("intraday_news")
    assert is_intraday_model(m) is True and runs_daily_strategy(m) is False


def test_normal_model_still_runs_daily():
    """普通日线模型必须照常走 —— 别把准入做成一刀切。"""
    m = _m("example_ma_golden_cross")
    assert is_external_rebalance_model(m) is False
    assert runs_daily_strategy(m) is True


def test_malformed_genome_does_not_raise():
    """genome 缺失/畸形时返回 False 而不是炸掉调用方(推荐信号是用户前端首屏)。"""
    class _Bad:
        genome = None
    assert is_external_rebalance_model(_Bad()) is False
    assert is_external_rebalance_model(object()) is False


def test_recommendation_path_excludes_both_kinds():
    """守卫: compat 的推荐信号必须用 runs_daily_strategy 收口, 不能再写内联判定。

    这条是防回归的 —— 上次就是因为那里单独维护了一份排除逻辑才漏的。
    """

    import pathlib as _pl
    _bff = _pl.Path(__file__).resolve().parents[1] / "app" / "api" / "user_bff"
    src = "\n".join(f.read_text(encoding="utf-8") for f in sorted(_bff.rglob("*.py")))
    assert "runs_daily_strategy" in src, "推荐信号未用集中判定 → 迟早再漏一种模型类型"


def test_no_inline_engine_checks_left():
    """全库不该再有 `.get("engine") == "external_rebalance"` 的内联判定。

    散落 6 处正是这次漏判的根因; 收口后用这条守住, 否则下次又会长回来。
    """
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    pat = re.compile(r'get\(\s*["\']engine["\']\s*\)\s*[!=]=\s*["\']external_rebalance["\']')
    bad = [str(p.relative_to(root)) for p in root.rglob("*.py")
           if p.name != "quant_models.py"
           and pat.search(p.read_text(encoding="utf-8"))]
    assert not bad, f"这些文件仍在内联判定 external_rebalance, 请改用 is_external_rebalance_model: {bad}"
