'max_tokens 是**正文预算**, 思考 headroom 由中间层统一补'
from __future__ import annotations

import ast
import inspect

import pytest

from app.services import ai_provider


@pytest.fixture(autouse=True)
def _chat_style(monkeypatch):

    monkeypatch.setattr(ai_provider, "current_api_style",
                        lambda: ai_provider.API_STYLE_CHAT)


def test_headroom_added_when_thinking_on(monkeypatch):
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.wire_max_tokens(4500) == 4500 + ai_provider.THINKING_HEADROOM_TOKENS


def test_responses_style_gets_no_headroom(monkeypatch):

    monkeypatch.setattr(ai_provider, "current_api_style",
                        lambda: ai_provider.API_STYLE_RESPONSES)
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.wire_max_tokens(100) == 100


def test_no_headroom_when_thinking_off(monkeypatch):
    """显式关闭思考时不补 —— 补了就是白白放宽正文上限。"""
    monkeypatch.setattr(ai_provider, "current_thinking_effort",
                        lambda: ai_provider.THINKING_OFF)
    assert ai_provider.wire_max_tokens(4500) == 4500


def test_upstream_default_counts_as_thinking_on(monkeypatch):
    '⚠️"跟随上游默认" **不等于关闭**'
    monkeypatch.setattr(ai_provider, "current_thinking_effort",
                        lambda: ai_provider.THINKING_UPSTREAM_DEFAULT)
    assert ai_provider.wire_max_tokens(4500) == 4500 + ai_provider.THINKING_HEADROOM_TOKENS


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_budget_passes_through(bad, monkeypatch):
    """0/负数不加工, 原样交给上游按它的默认处理(别凭空造出一个 8000)。"""
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.wire_max_tokens(bad) == bad


def test_headroom_covers_measured_worst_case():
    'headroom 必须高于**最坏观测**的思考量'
    assert ai_provider.THINKING_HEADROOM_TOKENS >= 13000, (
        "回归校验失败，请检查上方断言")


def test_off_uses_extra_body_thinking_disabled(monkeypatch):
    '关闭思考走 extra_body 的 thinking 开关'
    monkeypatch.setattr(ai_provider, "current_thinking_effort",
                        lambda: ai_provider.THINKING_OFF)
    kw = ai_provider.thinking_request_kwargs()
    assert kw == {"extra_body": {"thinking": {"type": "disabled"}}}
    assert "reasoning_effort" not in kw


@pytest.mark.parametrize("eff", ["low", "high", "max"])
def test_explicit_effort_sent(eff, monkeypatch):
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: eff)
    assert ai_provider.thinking_request_kwargs() == {"reasoning_effort": eff}


def test_upstream_default_sends_nothing(monkeypatch):
    """跟随上游默认 = 一个参数都不传(而不是传个我们猜的值)。"""
    monkeypatch.setattr(ai_provider, "current_thinking_effort",
                        lambda: ai_provider.THINKING_UPSTREAM_DEFAULT)
    assert ai_provider.thinking_request_kwargs() == {}


def test_invalid_setting_falls_back_to_upstream_default(monkeypatch):
    """配置里出现非法值时跟随上游默认, 不能崩、也不能瞎猜一个档位。"""
    monkeypatch.setattr(ai_provider.secrets_store, "get_ai_config",
                        lambda *a, **k: "ULTRA")
    assert ai_provider.current_thinking_effort() == ai_provider.THINKING_UPSTREAM_DEFAULT


_HEADROOM_EXEMPT = {"probe_thinking_effort"}


def _enclosing_function(tree: ast.AST, node: ast.AST) -> str:
    """找出 node 所在的最内层函数名。"""
    best, best_span = "", None
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.lineno <= node.lineno <= (fn.end_lineno or fn.lineno):
            span = (fn.end_lineno or fn.lineno) - fn.lineno
            if best_span is None or span < best_span:
                best, best_span = fn.name, span
    return best


def test_no_request_builder_passes_literal_token_limit():
    '棘轮: 发给上游的请求里**不许**出现字面的 max_tokens=/max_output_tokens='
    tree = ast.parse(inspect.getsource(ai_provider))
    offenders: list[str] = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        func = call.func
        if not (isinstance(func, ast.Attribute) and func.attr == "create"):
            continue
        owner = _enclosing_function(tree, call)
        if owner in _HEADROOM_EXEMPT:
            continue
        for kw in call.keywords:
            if kw.arg in ("max_tokens", "max_output_tokens"):
                offenders.append(f"{owner}() 第 {kw.value.lineno} 行 ({kw.arg}=)")
    assert not offenders, (
        "以下发请求处写了字面的 token 上限参数: " + "; ".join(offenders)
        + " —— 必须改成 `**token_limit_kwargs(...)`。它是单一真源, 同时负责补思考"
          "headroom 与「预算≤0 则不设上限」; 写死 kwargs 两件事都做不到。"
          "确需精确控制预算的测量工具请加进本文件的 _HEADROOM_EXEMPT 白名单并说明理由。")


def test_request_builders_do_use_the_helper():
    """反向锁: 上面那条只禁止错误写法, 这条确认**真的有人在用**正确写法。

    否则有人把三处 token 上限整个删光, 上一条测试会"通过"(没有违规写法), 而实际上
    预算控制已经消失 —— 空集永远满足"没有违规"。
    """
    tree = ast.parse(inspect.getsource(ai_provider))
    users: set[str] = set()
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        func = call.func
        if not (isinstance(func, ast.Attribute) and func.attr == "create"):
            continue
        for kw in call.keywords:
            if kw.arg is None and isinstance(kw.value, ast.Call) and \
                    isinstance(kw.value.func, ast.Name) and \
                    kw.value.func.id == "token_limit_kwargs":
                users.add(_enclosing_function(tree, call))
    assert len(users) >= 3, (
        f"只有 {sorted(users)} 在用 token_limit_kwargs, 少于已知的 3 个发送点"
        "(_run_openai_once / _stream_openai / _stream_responses) —— 是被删了还是改了写法?")


def test_exemption_list_is_not_empty_by_accident():
    """白名单里的函数必须真的存在 —— 免得改名后豁免悄悄失效或永远命中不到。"""
    for name in _HEADROOM_EXEMPT:
        assert hasattr(ai_provider, name), f"白名单里的 {name} 已不存在, 该清理了"


def test_zero_budget_omits_the_parameter(monkeypatch):
    '预算 ≤0 ⇒ **整个参数不传**, 而不是传个 max_tokens=0(那是无效值)'
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.token_limit_kwargs(0) == {}
    assert ai_provider.token_limit_kwargs(-1) == {}


def test_positive_budget_still_sends_limit(monkeypatch):
    monkeypatch.setattr(ai_provider, "current_thinking_effort", lambda: "high")
    assert ai_provider.token_limit_kwargs(4500) == {
        "max_tokens": 4500 + ai_provider.THINKING_HEADROOM_TOKENS}


def test_responses_style_uses_its_own_key(monkeypatch):
    """responses 口径的参数名是 max_output_tokens, 不是 max_tokens。"""
    monkeypatch.setattr(ai_provider, "current_api_style",
                        lambda: ai_provider.API_STYLE_RESPONSES)
    assert ai_provider.token_limit_kwargs(100, key="max_output_tokens") == {
        "max_output_tokens": 100}


def test_default_behaviour_unchanged_for_existing_callers():
    '⚠️「不设上限」只是**能力**, 现有业务调用点一个都没这么传'
    from app.services import news_ai as na
    from app.services import stock_analyzer as sa
    assert sa._DEFAULT_MAX_TOKENS > 0, "个股诊断默认预算被改成了「不设上限」"
    src = inspect.getsource(na)
    assert "max_tokens=4000" in src, "新闻分析默认预算变了, 确认是有意为之再改本测试"
