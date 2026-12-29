from __future__ import annotations

import pathlib

from app.services.ai_audit import get_pricing, set_pricing

FRONT = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "AIAudit.tsx"


QTADMIN_API = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
               / "lib" / "api" / "qtadmin.ts")


def test_tiered_write_preserves_both_tiers(tmp_path):
    """② 分档写入(前端现在的写法): 两档各自独立保存, 一个字段都不丢。"""
    set_pricing(tmp_path, {"deepseek-v4-flash": {
        "off": {"in": 1.5, "out": 4.5, "cache_in": 0.05},
        "peak": {"in": 3.0, "out": 9.0, "cache_in": 0.10}}})
    m = get_pricing(tmp_path)["models"]["deepseek-v4-flash"]
    assert m["off"] == {"in": 1.5, "out": 4.5, "cache_in": 0.05}
    assert m["peak"] == {"in": 3.0, "out": 9.0, "cache_in": 0.10}


def test_flat_write_flattens_tiers(tmp_path):
    '① 扁平写入把两档拍平'
    set_pricing(tmp_path, {"m": {
        "off": {"in": 1.5, "out": 4.5, "cache_in": 0.05},
        "peak": {"in": 3.0, "out": 9.0, "cache_in": 0.10}}})
    set_pricing(tmp_path, {"m": {"in": 1.5, "out": 4.5}})
    m = get_pricing(tmp_path)["models"]["m"]
    assert m["peak"]["out"] == 4.5, "扁平写入的既定语义就是两档同价"
    assert m["off"]["out"] == 4.5


def test_frontend_sends_tiered_not_flat():
    """③ 棘轮: 计价编辑器必须整条双档回传。

    判据落在**类型定义与保存函数的签名**上 —— 它们是"发什么形状"的单一真源。
    若有人把 draft 的类型改回 {in,out}, 这条会红。
    """
    src = FRONT.read_text(encoding="utf-8")
    assert "interface Tier" in src, "计价编辑器丢了分档类型定义"
    assert "{ off: Tier; peak: Tier }" in src, (
        "draft/save 的类型不是双档 —— 界面改价会把峰谷拍平(见本文件 docstring)")

    assert "Record<string, { in: number; out: number }>" not in src, (
        "计价编辑器仍有扁平 {in,out} 的状态类型, 会发出拍平请求")


def test_frontend_shows_budget_panel():
    """额度闸在界面上要看得见 —— 闸门自己不可见就等于要靠人肉记得去查。"""
    src = FRONT.read_text(encoding="utf-8")
    assert "function BudgetPanel()" in src and "<BudgetPanel />" in src
    assert "api.aiBudget" in src, "额度面板没调用 qtadmin 域的 aiBudget()"
    assert "ai_budget" in QTADMIN_API.read_text(encoding="utf-8"), (
        "qtadmin.ts 里的 aiBudget() 没接后端 /api/qtadmin/ai_budget")


def test_qtadmin_exposes_budget_endpoint():
    """后端要有对应端点(前端 BudgetPanel 依赖它)。"""
    import ast
    src = (pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "qtadmin.py"
           ).read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
    assert "ai_budget_status" in names
    assert '"/ai_budget"' in src
