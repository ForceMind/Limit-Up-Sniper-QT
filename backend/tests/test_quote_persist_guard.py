'行情写盘必须守交易时段'
from __future__ import annotations

import ast
import inspect

from app.services import quote_service

_WRITE_CALLS = {"flush_live_daily", "flush_live_daily_asset",
                "merge_live_daily_asset", "_flush_live_enriched"}


def _guarded_by_persist_ok(tree: ast.AST, node: ast.Call) -> bool:
    """node 是否处在某个 test 里含 `persist_ok` 名字的 if 块内。"""
    for parent in ast.walk(tree):
        if not isinstance(parent, ast.If):
            continue
        if not (parent.lineno <= node.lineno <= (parent.end_lineno or parent.lineno)):
            continue
        if any(isinstance(n, ast.Name) and n.id == "persist_ok"
               for n in ast.walk(parent.test)):
            return True
    return False


def test_every_daily_write_is_session_guarded():
    tree = ast.parse(inspect.getsource(quote_service))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else (
            f.id if isinstance(f, ast.Name) else "")
        if name not in _WRITE_CALLS:
            continue

        if not _guarded_by_persist_ok(tree, node):
            offenders.append(f"第 {node.lineno} 行 {name}(...)")


    src = inspect.getsource(quote_service)
    tree2 = ast.parse(src)
    impl_span = None
    for fn in ast.walk(tree2):
        if isinstance(fn, ast.FunctionDef) and fn.name == "_flush_live_enriched":
            impl_span = (fn.lineno, fn.end_lineno or fn.lineno)
            break
    if impl_span:
        offenders = [o for o in offenders
                     if not (impl_span[0] <= int(o.split(" ")[1]) <= impl_span[1])]
    assert not offenders, (
        "回归校验失败，请检查上方断言")


def test_watchlist_path_has_the_guard_line():
    """直接钉死 watchlist 路径里存在 persist_ok 赋值(与全市场路径同款)。"""
    src = inspect.getsource(quote_service)
    fn_src = src.split("def _fetch_watchlist_quotes", 1)[1].split("\n    def ", 1)[0]
    assert "persist_ok = self._is_trading_hours()" in fn_src, (
        "_fetch_watchlist_quotes 里没有交易时段判定 —— 2026-08-11 修的就是这条路径")
