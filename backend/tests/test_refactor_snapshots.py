from __future__ import annotations

import json
import re
from pathlib import Path

SNAP = Path(__file__).parent / "snapshots"
API_DIR = Path(__file__).resolve().parents[1] / "app" / "api"


def _current_routes() -> list[str]:
    from app.main import app
    return sorted({f"{m} {r.path}" for r in app.routes
                   for m in getattr(r, "methods", set()) if m != "HEAD"})


def _remote_sources() -> str:
    """remote 的源码: 现在是单文件 remote.py, 拆包后是 remote/ 目录 —— 两种形态都读,
    棘轮在重构前后无缝生效。"""
    texts = []
    single = API_DIR / "remote.py"
    if single.is_file():
        texts.append(single.read_text(encoding="utf-8"))
    pkg = API_DIR / "remote"
    if pkg.is_dir():
        texts += [p.read_text(encoding="utf-8") for p in sorted(pkg.rglob("*.py"))]
    assert texts, "remote 源码不存在? (remote.py 与 remote/ 都没找到)"
    return "\n".join(texts)


def _current_tasks() -> list[str]:
    """任务名 = if/elif 链的 `task == "x"` / `task in ("a","b")` + 注册表 `register("x")`。
    覆盖重构前(链)与重构后(注册表)两种写法。"""
    src = _remote_sources()
    names = set(re.findall(r'task\s*==\s*"([a-z0-9_]+)"', src))
    for grp in re.findall(r'task\s+in\s*\(([^)]+)\)', src):
        names |= set(re.findall(r'"([a-z0-9_]+)"', grp))
    names |= set(re.findall(r'register\(\s*"([a-z0-9_]+)"', src))
    return sorted(names)


def test_route_inventory_matches_snapshot() -> None:
    expected = json.loads((SNAP / "routes.json").read_text(encoding="utf-8"))
    actual = _current_routes()
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    assert not missing and not extra, (
        "路由清单偏离快照(重构搬丢/搬重了?)。\n"
        f"缺失 {len(missing)} 条: {missing[:10]}\n"
        f"多出 {len(extra)} 条: {extra[:10]}\n"
        "确属功能性增删才允许更新 tests/snapshots/routes.json(commit message 须说明)。"
    )


def test_remote_task_inventory_matches_snapshot() -> None:
    expected = json.loads((SNAP / "remote_tasks.json").read_text(encoding="utf-8"))
    actual = _current_tasks()
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    assert not missing and not extra, (
        "remote 任务清单偏离快照(if/elif→注册表迁移丢任务了?)。\n"
        f"缺失: {missing}\n多出: {extra}\n"
        "确属功能性增删才允许更新 tests/snapshots/remote_tasks.json。"
    )


def test_snapshots_are_nontrivial() -> None:
    """防"空快照通过": 两份快照必须有实质规模(本仓踩过空集通过的坑)。"""
    routes = json.loads((SNAP / "routes.json").read_text(encoding="utf-8"))
    tasks = json.loads((SNAP / "remote_tasks.json").read_text(encoding="utf-8"))
    assert len(routes) >= 250, f"路由快照只有 {len(routes)} 条, 不像全量"
    assert len(tasks) >= 50, f"任务快照只有 {len(tasks)} 个, 不像全量"
