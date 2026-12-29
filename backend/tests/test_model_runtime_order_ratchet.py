"""Only the shared model runtime places simulated model orders."""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"


RUNTIME = "services/model_runtime.py"


MIGRATION_PENDING: dict[str, str] = {}


PERMANENT = {
    "api/paper.py": "用户手工模拟盘下单",


    "services/follow_engine.py": "跟随投递/建仓写的是跟随者账户, 是模型运行结果的消费者"
                                 "而非执行路径; 走 RuntimeLedger 会污染模型 outbox 并"
                                 "换掉幂等键(Phase C5 定案, 理由见上)",


    "api/remote/tasks/diag.py": "部署冒烟自检(smoke_test task)的隔离账户, 与 api/paper.py 的"
                                "smoke_test 同一性质、同一豁免理由, 只是换了鉴权入口",
}

ALLOWED = {RUNTIME, *MIGRATION_PENDING, *PERMANENT}


def _receiver_name(node: ast.Attribute) -> str:
    """取调用接收者的名字: `ledger.buy` → ledger; `self.ledger.buy` → ledger。"""
    v = node.value
    if isinstance(v, ast.Name):
        return v.id
    if isinstance(v, ast.Attribute):
        return v.attr
    return ""


def _direct_order_callers() -> dict[str, list[int]]:
    '全仓扫 `<任意>.buy(...)` / `<任意>.sell(...)`, 排除经 RuntimeLedger 的那种'
    hits: dict[str, list[int]] = {}
    for p in sorted(APP.rglob("*.py")):
        rel = p.relative_to(APP).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:      # pragma: no cover
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("buy", "sell")
                    and _receiver_name(node.func) != "ledger"):
                hits.setdefault(rel, []).append(node.lineno)
    return hits


def test_no_new_direct_order_paths():
    """① 除白名单外, 谁都不许直接调账户下单 —— 新写的路径什么都不做就会被拦。"""
    offenders = {f: lines for f, lines in _direct_order_callers().items()
                 if f not in ALLOWED}
    assert not offenders, (
        f"这些模块绕过 ModelRuntime 直接调了账户下单: {offenders}。\n"
        "模型下单必须走 ModelRuntime。\n"
        "如果确实是一条新的执行路径, 迁进 ModelRuntime; 如果确实与模型运行无关, "
        "加进 PERMANENT 并在 review 里说明理由。")


def test_whitelist_only_shrinks():
    """② 白名单里的文件必须**仍在**直调 —— 迁完不删就红, 保证棘轮只往一个方向走。

    没有这条, 白名单会变成只进不出的垃圾场, C2/C3/C5 的进度就再也不可度量了。
    """
    callers = _direct_order_callers()
    stale = [f for f in (MIGRATION_PENDING | PERMANENT) if f not in callers]
    assert not stale, (
        f"白名单条目已经不再直调账户下单, 请删掉它们: {stale}。"
        "白名单只能变短 —— 它就是 C2/C3/C5 的进度条。")


def test_daily_path_no_longer_orders_directly():
    """③ C1 的验收点: 日线路径(model_runner)已经不再自己下单。

    单独立一条而不是靠 ①, 是因为 ① 的失败信息是"有人违规", 而这里要表达的是
    "C1 做完了没有" —— 这条红意味着日线迁移回退了。
    """
    callers = _direct_order_callers()
    assert "services/model_runner.py" not in callers, (
        f"model_runner 又直接下单了(行号 {callers.get('services/model_runner.py')}) —— "
        "日线路径必须经 ModelRuntime, 否则记账/outbox 又会各写各的。")


def test_intraday_path_no_longer_orders_directly():
    '③b C2 的验收点: 盘中路径(intraday_signal)已经不再自己下单'
    callers = _direct_order_callers()
    assert "services/intraday_signal.py" not in callers, (
        f"intraday_signal 又直接下单了(行号 {callers.get('services/intraday_signal.py')}) —— "
        "盘中出场/买入必须经 ModelRuntime, 否则 run-lock 与 outbox 配对又各写各的。")


def test_external_rebalance_path_no_longer_orders_directly():
    """External rebalancing submits orders through the shared runtime."""
    callers = _direct_order_callers()
    assert "services/bar_nn_live.py" not in callers, (
        f"bar_nn_live 又直接下单了(行号 {callers.get('services/bar_nn_live.py')}) —— "
        "外部调仓必须经 ModelRuntime。")


def test_migration_pending_is_empty():
    '③d 三条路径全部迁完'
    assert MIGRATION_PENDING == {}, (
        f"还有未迁的执行路径: {MIGRATION_PENDING}。若是新加进来的, 说明有人绕过了"
        "ModelRuntime 又把自己写进了白名单 —— 白名单只能变短。")


def test_runtime_is_the_single_home():
    """④ 收口的另一半: ModelRuntime 确实在下单(不是个空壳)。"""
    callers = _direct_order_callers()
    assert RUNTIME in callers, (
        f"{RUNTIME} 里没有账户下单调用 —— 收口收了个寂寞, 或者文件被挪走了。")
