"""G3: AI 策略配置生成 —— 提示词从schema派生 + 严格JSON解析 + 走中间层(mock)。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import polars as pl
import pytest

from app.strategy import ai_strategy_builder as B
from app.strategy.engine import StrategyEngine

_BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "strategy" / "builtin"


def _engine() -> StrategyEngine:
    return StrategyEngine(enriched_loader=lambda _d: pl.DataFrame(), strategy_dirs=[_BUILTIN_DIR])


def test_system_prompt_derived_from_schema():
    p = B.build_system_prompt(_engine())

    assert "example_macd_golden" in p
    assert "example_ma_golden_cross" in p
    assert "price_min" in p and "amount_min" in p
    assert "turnover_rate" in p
    assert '"base_id"' in p and "只" in p


def test_parse_plain_json():
    obj = B.parse_config_json('{"base_id": "example_ma_golden_cross", "name": "x"}')
    assert obj["base_id"] == "example_ma_golden_cross"


def test_parse_fenced_json():
    txt = '```json\n{"base_id": "a", "limit": 30}\n```'
    obj = B.parse_config_json(txt)
    assert obj["limit"] == 30


def test_parse_json_with_surrounding_text():
    txt = '这是你要的配置:\n{"base_id": "a", "name": "y"}\n以上。'
    obj = B.parse_config_json(txt)
    assert obj["name"] == "y"


def test_parse_rejects_non_object():
    with pytest.raises(ValueError):
        B.parse_config_json("[1,2,3]")
    with pytest.raises(ValueError):
        B.parse_config_json("没有json")


def test_generate_strategy_config_uses_middle_layer(monkeypatch):
    captured = {}

    async def _fake(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return '{"base_id": "example_ma_golden_cross", "name": "均线", "params": {"vol_ratio_min": 1.0}}'

    monkeypatch.setattr(B, "generate_ai_text", _fake)
    cfg = asyncio.run(B.generate_strategy_config(_engine(), "帮我做个均线拉升的票", data_dir="x"))
    assert cfg["base_id"] == "example_ma_golden_cross"

    assert captured["kwargs"]["purpose"] == "ai_strategy_config"
    assert captured["kwargs"]["data_dir"] == "x"

    assert [m["role"] for m in captured["messages"]] == ["system", "user"]


def test_generate_rejects_empty_prompt():
    with pytest.raises(ValueError):
        asyncio.run(B.generate_strategy_config(_engine(), "   "))


def test_refine_uses_middle_layer_with_context(monkeypatch):
    captured = {}

    async def _fake(messages, **kwargs):
        captured["kwargs"] = kwargs
        captured["messages"] = messages
        return '{"base_id": "example_ma_golden_cross", "name": "x", "risk": {"stop_loss": -0.05}}'

    monkeypatch.setattr(B, "generate_ai_text", _fake)
    cur = {"base_id": "example_ma_golden_cross", "risk": {"stop_loss": -0.06}}
    cfg = asyncio.run(B.refine_strategy_config(_engine(), cur, "把止损改成-5%", data_dir="x"))
    assert cfg["risk"]["stop_loss"] == -0.05
    assert captured["kwargs"]["purpose"] == "ai_strategy_config_refine"
    assert "当前策略配置" in captured["messages"][1]["content"]


def test_refine_rejects_empty_instruction():
    with pytest.raises(ValueError):
        asyncio.run(B.refine_strategy_config(_engine(), {}, "   "))
