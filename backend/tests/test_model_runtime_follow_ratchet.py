"""Follower delivery occurs through the shared runtime."""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

DELIVER = "deliver_pending_actions"


RUNTIME = "services/model_runtime.py"


ENGINE = "services/follow_engine.py"


MIGRATION_PENDING: dict[str, str] = {}

ALLOWED = {RUNTIME, *MIGRATION_PENDING}


def _deliver_callers() -> dict[str, list[int]]:
    '全仓扫 `deliver_pending_actions(...)` 的调用点(含 `mod.deliver_pending_actions(...)`)'
    hits: dict[str, list[int]] = {}
    for p in sorted(APP.rglob("*.py")):
        rel = p.relative_to(APP).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:      # pragma: no cover
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            called = (f.id if isinstance(f, ast.Name)
                      else f.attr if isinstance(f, ast.Attribute) else "")
            if called == DELIVER:
                hits.setdefault(rel, []).append(node.lineno)
    return hits


def test_no_new_delivery_points():
    """① 除白名单外, 谁都不许自己触发跟随投递 —— 投递是运行完自动发生的事。"""
    offenders = {f: lines for f, lines in _deliver_callers().items()
                 if f not in ALLOWED}
    assert not offenders, (
        "回归校验失败，请检查上方断言")


def test_delivery_whitelist_only_shrinks():
    """② 白名单里的文件必须**仍在**自己调 deliver —— 迁完不删就红。"""
    callers = _deliver_callers()
    stale = [f for f in MIGRATION_PENDING if f not in callers]
    assert not stale, (
        f"白名单条目已经不再自己触发投递, 请删掉它们: {stale}。"
        "白名单只能变短 —— 它就是 C2/C3 的进度条。")


def test_runtime_is_the_delivery_exit():
    """③ C5 的验收点: 投递确实接在 runtime 出口(不是个空壳)。"""
    callers = _deliver_callers()
    assert RUNTIME in callers, (
        f"{RUNTIME} 里没有跟随投递调用 —— 出口收了个寂寞, 或者被谁挪走了。")


def test_daily_path_no_longer_delivers_itself():
    '④ C5 的另一半: 日线路径(model_runner)不再自己调 deliver'
    callers = _deliver_callers()
    assert "services/model_runner.py" not in callers, (
        f"model_runner 又自己触发投递了(行号 {callers.get('services/model_runner.py')}) —— "
        "投递必须由 ModelRuntime 出口统一负责。")


def test_intraday_path_no_longer_delivers_itself():
    '⑤ C2 的验收点: 盘中路径(intraday_signal)不再自己调 deliver'
    callers = _deliver_callers()
    assert "services/intraday_signal.py" not in callers, (
        f"intraday_signal 又自己触发投递了(行号 {callers.get('services/intraday_signal.py')}) —— "
        "投递必须由 ModelRuntime 出口统一负责。")


def test_external_rebalance_path_no_longer_delivers_itself():

    callers = _deliver_callers()
    assert "services/bar_nn_live.py" not in callers, (
        f"bar_nn_live 又自己触发投递了(行号 {callers.get('services/bar_nn_live.py')}) —— "
        "投递必须由 ModelRuntime 出口统一负责。")


def test_delivery_migration_pending_is_empty():
    """⑦ 投递触发点收敛完成 —— 白名单应当是空的(它是 C2/C3 的进度条)。"""
    assert MIGRATION_PENDING == {}, (
        f"还有路径自己触发投递: {MIGRATION_PENDING} —— 白名单只能变短。")
