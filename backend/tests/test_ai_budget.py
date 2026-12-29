from __future__ import annotations

import ast
import json
import pathlib

import pytest

from app.services import ai_budget

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def _spend(dd, n: int, cost_each: float, *, day="2026-08-17"):
    '往审计账本塞 n 条记录, 每条**折算成 cost_each 元的 token 量**'
    d = pathlib.Path(dd) / "ai_audit"
    d.mkdir(parents=True, exist_ok=True)
    out_tokens = round(cost_each / 4.0 * 1e6)
    with (d / f"{day[:7]}.jsonl").open("a", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({"ts": f"{day}T20:0{i % 10}:00+08:00",
                                "purpose": "x", "function": "y", "model": "m",
                                "prompt_tokens": 0, "completion_tokens": out_tokens,
                                "price_tier": "off",
                                "cost_cny": cost_each, "ok": True}) + "\n")
    ai_budget.invalidate()


@pytest.fixture(autouse=True)
def _fixed_day(monkeypatch):
    monkeypatch.setattr(ai_budget, "_today_cn", lambda: "2026-08-17")
    ai_budget.invalidate()


def _limits(monkeypatch, budget=6.0, calls=1500, ratio=0.6):
    monkeypatch.setattr(ai_budget, "limits",
                        lambda: {"budget_cny": budget, "max_calls": calls,
                                 "deferrable_ratio": ratio})


def test_under_budget_passes(tmp_path, monkeypatch):
    _limits(monkeypatch)
    _spend(tmp_path, 10, 0.01)
    assert ai_budget.check(tmp_path, purpose="news_backlog")[0] is True


def test_cost_axis_blocks_deferrable_first(tmp_path, monkeypatch):
    """② 花到 60%(3.6元)时: 可延迟的停, 交易依赖的还能跑。"""
    _limits(monkeypatch, budget=6.0)
    _spend(tmp_path, 1, 3.7)
    ok_def, why = ai_budget.check(tmp_path, purpose="news_backlog:新闻结构化分析(15条)")
    assert ok_def is False and "花费" in why and "3.60" in why
    assert ai_budget.check(tmp_path, purpose="intraday_signal:新闻结构化分析(15条)")[0] is True


def test_cost_axis_eventually_blocks_critical_too(tmp_path, monkeypatch):
    """满额度也是有尽头的 —— 否则"高优先级"就成了无限额度。"""
    _limits(monkeypatch, budget=6.0)
    _spend(tmp_path, 1, 6.5)
    assert ai_budget.check(tmp_path, purpose="intraday_signal")[0] is False
    assert ai_budget.check(tmp_path, purpose="diagnose")[0] is False


def test_call_count_axis_blocks_even_when_calls_are_cheap(tmp_path, monkeypatch):
    """① 次数轴单独生效: 每次 0 元也要被拦 —— 这正是 8-17 那个循环的形态
    (重复请求大量命中本地缓存, 花费≈0, 但仍在空转)。"""
    _limits(monkeypatch, budget=6.0, calls=100, ratio=0.6)
    _spend(tmp_path, 61, 0.0)
    ok, why = ai_budget.check(tmp_path, purpose="news_backlog")
    assert ok is False and "次数" in why
    assert ai_budget.check(tmp_path, purpose="intraday_signal")[0] is True
    _spend(tmp_path, 45, 0.0)
    assert ai_budget.check(tmp_path, purpose="intraday_signal")[0] is False


def test_unregistered_purpose_defaults_to_deferrable(tmp_path, monkeypatch):
    """③ 默认强制: 没登记的用途(含空)按可延迟处理, 不是按满额度放行。"""
    _limits(monkeypatch, budget=6.0)
    _spend(tmp_path, 1, 3.7)
    for p in ("", "某个新功能", "backfill", "news_analysis"):
        assert ai_budget.check(tmp_path, purpose=p)[0] is False, p


def test_yesterdays_spend_does_not_count(tmp_path, monkeypatch):
    """日额度 = **当日**。昨天花超了不该把今天也堵死。"""
    _limits(monkeypatch, budget=6.0)
    _spend(tmp_path, 1, 99.0, day="2026-08-16")
    assert ai_budget.check(tmp_path, purpose="news_backlog")[0] is True


def test_status_tells_the_truth(tmp_path, monkeypatch):
    _limits(monkeypatch, budget=6.0, calls=1500)
    _spend(tmp_path, 3, 1.0)
    st = ai_budget.status(tmp_path)
    assert abs(st["cost_cny"] - 3.0) < 1e-6 and st["calls"] == 3
    assert st["cost_pct"] == 50.0
    assert st["deferrable_blocked"] is False and st["critical_blocked"] is False
    _spend(tmp_path, 1, 1.0)
    st2 = ai_budget.status(tmp_path)
    assert st2["deferrable_blocked"] is True and st2["critical_blocked"] is False


def test_zero_limits_mean_unlimited(tmp_path, monkeypatch):
    """两轴都设 0 = 不限(本地开发用)。但**默认值不是 0**(见 config)。"""
    _limits(monkeypatch, budget=0, calls=0)
    _spend(tmp_path, 5000, 10.0)
    assert ai_budget.check(tmp_path, purpose="whatever")[0] is True


def test_default_config_is_actually_capped():
    """③ 的另一半: 出厂配置必须是**有限额**的, 不能默认不限。"""
    from app.config import settings
    assert settings.ai_daily_budget_cny > 0
    assert settings.ai_daily_max_calls > 0
    assert 0 < settings.ai_deferrable_ratio <= 1


def test_both_public_exits_are_gated():
    """⑤ 两个公开出口(generate_ai_text / stream_ai_text)都必须调 _budget_gate。

    只拦一个 = 给失控留半扇门。流式那条尤其危险: 它**不写审计**, 事后连查都难查。
    """
    src = (APP / "services" / "ai_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for name in ("generate_ai_text", "stream_ai_text"):
        fn = next(f for f in ast.walk(tree)
                  if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == name)
        calls = {getattr(n.func, "id", "") or getattr(n.func, "attr", "")
                 for n in ast.walk(fn) if isinstance(n, ast.Call)}
        assert "_budget_gate" in calls, f"{name} 没过额度闸 —— 新调用点会绕过上限"


def test_gate_raises_typed_error_not_silent_empty():
    '④ 超限必须**抛错**'
    src = (APP / "services" / "ai_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(f for f in ast.walk(tree)
              if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
              and f.name == "_budget_gate")
    assert any(isinstance(n, ast.Raise) for n in ast.walk(fn)), "闸门必须 raise, 不能静默返回"
    assert issubclass(ai_budget.BudgetExceeded, RuntimeError)


def test_gate_recomputes_from_current_prices_not_stored_cost(tmp_path, monkeypatch):

    _limits(monkeypatch, budget=6.0)
    d = pathlib.Path(tmp_path) / "ai_audit"
    d.mkdir(parents=True, exist_ok=True)

    (d / "2026-08.jsonl").write_text(json.dumps({
        "ts": "2026-08-17T20:00:00+08:00", "purpose": "x", "function": "y",
        "model": "deepseek-v4-flash", "prompt_tokens": 0,
        "completion_tokens": 1_000_000, "price_tier": "off",
        "cost_cny": 0.01, "ok": True}) + "\n", encoding="utf-8")
    ai_budget.invalidate()

    use = ai_budget.today_usage(tmp_path, force=True)
    assert abs(use["cost_cny"] - 4.0) < 1e-6, (
        f"应按当前价目(空闲 4.0元/百万输出)重算成 4.0 元, 而不是信记录里的 0.01: {use}")

    assert ai_budget.check(tmp_path, purpose="news_backlog")[0] is False


def test_old_records_without_price_tier_infer_from_timestamp(tmp_path, monkeypatch):
    """老记录没有 price_tier 字段(本次改动之前写的) → 按 ts 推档, 不能崩也不能算 0。"""
    _limits(monkeypatch, budget=100.0)
    d = pathlib.Path(tmp_path) / "ai_audit"
    d.mkdir(parents=True, exist_ok=True)
    (d / "2026-08.jsonl").write_text(json.dumps({
        "ts": "2026-08-17T10:00:00+08:00",
        "purpose": "x", "function": "y", "model": "deepseek-v4-flash",
        "prompt_tokens": 0, "completion_tokens": 1_000_000, "ok": True}) + "\n",
        encoding="utf-8")
    ai_budget.invalidate()
    use = ai_budget.today_usage(tmp_path, force=True)
    assert abs(use["cost_cny"] - 8.0) < 1e-6, f"10点属高峰, 应按 8.0元/百万算: {use}"


def test_ledger_read_failure_fails_closed_for_deferrable(tmp_path, monkeypatch):

    _limits(monkeypatch, budget=6.0)
    monkeypatch.setattr(ai_budget, "_today_cn", lambda: "2026-08-17")

    from app.services import ai_audit
    def _boom(*a, **k):
        raise RuntimeError("账本损坏")
    monkeypatch.setattr(ai_audit, "read", _boom)
    ai_budget.invalidate()

    use = ai_budget.today_usage(tmp_path, force=True)
    assert use["read_error"], "读失败必须留痕, 不能装作花了 0 元"

    ok_def, why = ai_budget.check(tmp_path, purpose="news_backlog")
    assert ok_def is False and "账本读取失败" in why
    assert ai_budget.check(tmp_path, purpose="intraday_signal")[0] is True


def test_read_reports_file_level_failure_instead_of_silently_dropping_month(tmp_path, monkeypatch):

    from pathlib import Path as _Path

    from app.services import ai_audit
    _spend(tmp_path, 3, 1.0)

    target = tmp_path / "ai_audit" / "2026-08.jsonl"
    orig_read_text = _Path.read_text

    def _boom_for_target(self, *a, **k):
        if self == target:
            raise OSError("模拟磁盘读取失败")
        return orig_read_text(self, *a, **k)

    monkeypatch.setattr(_Path, "read_text", _boom_for_target)

    page = ai_audit.read(tmp_path, limit=100, month="2026-08")
    assert page["read_errors"], "文件读失败必须留痕在 read_errors 里"
    assert page["total"] == 0 and page["sum_cost_cny"] == 0, (
        "读失败的月份确实拿不到记录(这本身没问题), 但必须伴随 read_errors 标记")


def test_ledger_partial_read_failure_fails_closed_too(tmp_path, monkeypatch):
    '②与上面 `test_ledger_read_failure_fails_closed_for_deferrable` 是同一个'
    _limits(monkeypatch, budget=6.0)

    from app.services import ai_audit

    def _partial_fail(*a, **k):
        return {"items": [], "total": 0, "sum_tokens": 0, "sum_cost_cny": 0,
                "months": [], "cache_hit_tokens": 0, "prompt_tokens": 0,
                "cache_hit_rate": None, "read_errors": ["2026-08.jsonl: 模拟磁盘错误"]}

    monkeypatch.setattr(ai_audit, "read", _partial_fail)
    ai_budget.invalidate()

    use = ai_budget.today_usage(tmp_path, force=True)
    assert use["read_error"], "单文件读失败也必须留痕, 不能装作这个月没数据"

    ok_def, why = ai_budget.check(tmp_path, purpose="news_backlog")
    assert ok_def is False and "账本读取失败" in why
    assert ai_budget.check(tmp_path, purpose="intraday_signal")[0] is True


def test_mutation_ignoring_read_errors_would_report_zero_cost(tmp_path, monkeypatch):

    _limits(monkeypatch, budget=6.0)

    from app.services import ai_audit

    def _partial_fail(*a, **k):
        return {"items": [], "read_errors": ["2026-08.jsonl: 模拟磁盘错误"]}

    monkeypatch.setattr(ai_audit, "read", _partial_fail)

    def _pre_fix_today_usage(data_dir):


        page = ai_audit.read(data_dir, limit=100000, offset=0, month="2026-08")
        calls = sum(1 for _ in page.get("items", []))
        return {"cost_cny": 0.0, "calls": calls, "read_error": ""}

    pre_fix = _pre_fix_today_usage(tmp_path)
    assert not pre_fix["read_error"], (
        "还原的修复前实现必须复现'没有read_error标记'(报0元全放行), 否则本用例没测到点子上")

    ai_budget.invalidate()
    real = ai_budget.today_usage(tmp_path, force=True)
    assert real["read_error"], "修复后的真实实现必须设置 read_error, 不能让这种情况悄悄过去"


def test_gate_offloads_ledger_io_to_thread():

    src = (APP / "services" / "ai_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(f for f in ast.walk(tree)
              if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
              and f.name == "_budget_gate")
    assert isinstance(fn, ast.AsyncFunctionDef), "_budget_gate 必须是 async(才能 to_thread)"
    calls = {getattr(n.func, "attr", "") for n in ast.walk(fn) if isinstance(n, ast.Call)}
    assert "to_thread" in calls, "账本读取必须挪出事件循环(to_thread)"
