from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = Path(__file__).resolve().parents[1]

TEMPLATE_FILES = [
    ROOT / "README.md",
    ROOT / ".env.example",
    ROOT / "deploy-qt.sh",
]

_STALE_KEY = "AI_DAILY_TOKEN_BUDGET"
_REAL_KEYS = ("AI_DAILY_BUDGET_CNY", "AI_DAILY_MAX_CALLS")


def test_no_template_references_the_ignored_env_var():
    offenders = [str(p) for p in TEMPLATE_FILES if _STALE_KEY in p.read_text(encoding="utf-8")]
    assert not offenders, (
        f"{_STALE_KEY} 会被 Settings(extra='ignore')静默丢弃, 从不生效, "
        f"不该再出现在这些模板里: {offenders}")


def test_templates_reference_the_real_ai_budget_env_vars():
    for p in TEMPLATE_FILES:
        text = p.read_text(encoding="utf-8")
        for key in _REAL_KEYS:
            assert key in text, f"{p} 缺少真正生效的配置项 {key}"


def test_template_defaults_match_settings_defaults():
    from app.config import Settings

    s = Settings(_env_file=None)
    for p in TEMPLATE_FILES:
        text = p.read_text(encoding="utf-8")
        m = re.search(r"AI_DAILY_BUDGET_CNY=(\S+)", text)
        assert m, f"{p} 里 AI_DAILY_BUDGET_CNY 格式不对或缺失"
        assert float(m.group(1)) == s.ai_daily_budget_cny, (
            f"{p} 里 AI_DAILY_BUDGET_CNY 默认值与 Settings.ai_daily_budget_cny "
            f"({s.ai_daily_budget_cny})不一致, 改默认值时忘了同步文档")
        m = re.search(r"AI_DAILY_MAX_CALLS=(\S+)", text)
        assert m, f"{p} 里 AI_DAILY_MAX_CALLS 格式不对或缺失"
        assert int(m.group(1)) == s.ai_daily_max_calls, (
            f"{p} 里 AI_DAILY_MAX_CALLS 默认值与 Settings.ai_daily_max_calls "
            f"({s.ai_daily_max_calls})不一致, 改默认值时忘了同步文档")


def test_mutation_stale_key_would_be_silently_ignored_by_settings():
    """变异: 证明 `AI_DAILY_TOKEN_BUDGET` 这个键即使真的设了环境变量也不生效
    ——这是它被判定为"文档描述了不存在的配置项"的直接证据, 不是凭空断言。"""
    import os

    from app.config import Settings

    os.environ["AI_DAILY_TOKEN_BUDGET"] = "999999"
    try:
        s = Settings(_env_file=None)
    finally:
        del os.environ["AI_DAILY_TOKEN_BUDGET"]
    assert not hasattr(s, "ai_daily_token_budget"), (
        "Settings 不该有这个字段, 否则本用例的前提假设就错了")

    assert s.ai_daily_budget_cny == 6.0
    assert s.ai_daily_max_calls == 1500
