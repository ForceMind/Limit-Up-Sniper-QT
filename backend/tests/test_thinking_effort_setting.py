'思考强度设置项: 存取、非法值处置、以及**不许顺带改动 temperature 行为**'
from __future__ import annotations

import ast
import inspect

import pytest

from app.services import ai_provider


@pytest.mark.parametrize("stored,expect", [
    ("low", "low"), ("high", "high"), ("max", "max"),
    ("off", "off"),
    ("HIGH", "high"), ("  max  ", "max"),
    ("", ""), (None, ""),
    ("ultra", ""), ("none", ""), ("0", ""),
])
def test_current_thinking_effort_parsing(stored, expect, monkeypatch):
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda *a, **k: stored)
    assert ai_provider.current_thinking_effort() == expect


def test_invalid_value_is_not_silently_promoted(monkeypatch):
    """非法值退回""(跟随上游), **不许**悄悄替成 high。

    悄悄替会让用户以为自己设的档位生效了 —— 与本仓"静默回退就是撒谎"同类。
    注意 "" 本身不等于关闭: 上游默认是**开启且 high**。
    """
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda *a, **k: "ULTRA")
    assert ai_provider.current_thinking_effort() == ""
    assert ai_provider.thinking_enabled() is True, '"跟随上游"仍然是开启思考'
    assert ai_provider.thinking_request_kwargs() == {}, "非法值不该凭空下发一个档位"


_SENDERS = {"_run_openai_once", "_stream_openai", "_stream_responses"}


def test_thinking_kwargs_never_carry_temperature(monkeypatch):
    """思考参数里不许夹带 temperature —— 那是另一件事, 不该被开关顺带改。"""
    for eff in ("off", "low", "high", "max", ""):
        monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda e=eff: e)
        kw = ai_provider.thinking_request_kwargs()
        assert "temperature" not in kw
        assert "top_p" not in kw
        extra = kw.get("extra_body") or {}
        assert "temperature" not in extra


def test_senders_temperature_is_caller_value_not_thinking_derived():
    '棘轮: 三个发送点的 temperature 实参必须是**调用方传进来的那个变量**'
    tree = ast.parse(inspect.getsource(ai_provider))
    offenders: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.name not in _SENDERS:
            continue
        for call in ast.walk(fn):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            if not (isinstance(f, ast.Attribute) and f.attr == "create"):
                continue
            for kw in call.keywords:
                if kw.arg != "temperature":
                    continue
                if not (isinstance(kw.value, ast.Name) and kw.value.id == "temperature"):
                    offenders.append(f"{fn.name}() 第 {kw.value.lineno} 行")
    assert not offenders, (
        "回归校验失败，请检查上方断言")


def test_business_temperature_values_untouched():
    '6 处业务 temperature 保持原值'
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    expected = {
        "api/strategy.py": "temperature=0,",
        "services/news_ai.py": "temperature=0.2,",
        "services/lhb_review.py": "temperature=0.3,",
        "services/financial_analyzer.py": "temperature=0.4,",
        "services/market_recap.py": "temperature=0.5,",
        "services/stock_analyzer.py": "temperature=0.5,",
    }
    for rel, needle in expected.items():
        src = (root / rel).read_text(encoding="utf-8")
        assert needle in src, (
            "回归校验失败，请检查上方断言")
