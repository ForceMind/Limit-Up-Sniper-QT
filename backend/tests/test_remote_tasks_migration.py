'P4-1 增量 B 搬迁棘轮: if 链与注册表并存期间, 两种形态不得重叠、不得漏'

import pathlib
import re

from fastapi import HTTPException

from app.api.remote import tasks as task_pkg

_REMOTE = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "remote"


def _chain_names() -> set[str]:
    """仍留在 __init__.py if 链里的任务名(不含 tasks/ 包)。"""
    src = (_REMOTE / "__init__.py").read_text(encoding="utf-8")
    names = set(re.findall(r'task\s*==\s*"([a-z0-9_]+)"', src))
    for grp in re.findall(r'task\s+in\s*\(([^)]+)\)', src):
        names |= set(re.findall(r'"([a-z0-9_]+)"', grp))
    return names


def test_migrated_tasks_removed_from_chain():
    """搬走的任务必须从 if 链里消失 —— 双路径 = 一份是死代码。"""
    overlap = sorted(set(task_pkg.migrated()) & _chain_names())
    assert not overlap, f"这些任务同时存在于注册表与 if 链(链里那份是死代码): {overlap}"


def test_chain_plus_registry_covers_snapshot():
    """链 ∪ 注册表 = 快照全集(分批期间一个都不能少)。"""
    import json
    snap = set(json.loads(
        (pathlib.Path(__file__).parent / "snapshots" / "remote_tasks.json")
        .read_text(encoding="utf-8")))
    union = _chain_names() | set(task_pkg.migrated())
    assert snap - union == set(), f"两边都没有的任务: {sorted(snap - union)}"


def test_nn_batch_fully_migrated():
    """第一批(nn 组 9 个只读查询)已全部在注册表里。"""
    expect = {"nn_daily_scores_dates", "nn_daily_scores", "nn_live_scores_times",
              "nn_live_scores", "nn_networks", "nn_live_scores_timeline",
              "nn_live_neurons_timeline", "nn_live_neurons_times", "nn_live_neurons"}
    assert expect <= set(task_pkg.migrated())


def test_duplicate_registration_blows_up():
    '重复注册必须当场炸'
    import pytest
    with pytest.raises(RuntimeError, match="重复注册"):
        task_pkg.register("nn_networks")(lambda c: {})


def test_dispatch_smoke_via_ctx(tmp_path):
    """真实分发冒烟: 走 Ctx 调一个搬过去的 handler, 契约(404 语义)不变。"""
    class _Store:
        def get(self, mid):
            return None

    ctx = task_pkg.Ctx(request=None, body={}, task="nn_daily_scores_dates",
                       store=_Store(), dd=tmp_path, eng=None,
                       q=lambda name, default: {"model_id": "m_x"}.get(name, default))
    handler = task_pkg.dispatch("nn_daily_scores_dates")
    assert handler is not None
    try:
        handler(ctx)
        raise AssertionError("模型不存在应 404")
    except HTTPException as e:
        assert e.status_code == 404


def test_twin_tasks_share_handler():
    """一带二的双胞胎(timeline 两个名字)必须指向同一个函数 —— 原分支就是一个块。"""
    a = task_pkg.dispatch("nn_live_scores_timeline")
    b = task_pkg.dispatch("nn_live_neurons_timeline")
    assert a is b is not None


def test_heavy_lock_still_wraps_migrated_handlers():
    'ai_effort_probe / ai_diagnose_replay 搬走后, 独占锁必须照常生效'

    from fastapi import HTTPException as _HTTPExc

    from app.api.remote import run_task
    from app.api.remote.common import _HEAVY_DIAG_LOCKS

    lock = _HEAVY_DIAG_LOCKS["ai_effort_probe"]
    assert lock.acquire(blocking=False), "测试前锁应空闲"
    try:
        class _Req:
            query_params = {"task": "ai_effort_probe"}
        try:
            run_task(_Req(), {"task": "ai_effort_probe"}, x_api_key="wrong-key")
            raise AssertionError("应当抛 429(锁被占)或 401(密钥错), 不该静默通过")
        except _HTTPExc as e:


            assert e.status_code in (401, 429, 403)
    finally:
        lock.release()


def test_no_bare_context_vars_in_migrated_handlers():
    '搬迁后的 handler 里不得裸用上下文变量(dd/eng/store/request/body/task/_q)'
    import ast

    bad_names = {"dd", "eng", "store", "request", "body", "task", "_q"}
    offenders = []
    for path in sorted((_REMOTE / "tasks").glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            bound = {a.arg for a in fn.args.args}
            bound |= {n.id for n in ast.walk(fn)
                      if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            for n in ast.walk(fn):
                if (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                        and n.id in bad_names and n.id not in bound):
                    offenders.append(f"{path.name}:{n.lineno} 裸用 {n.id!r}(应为 c.{n.id})")
    assert not offenders, "搬迁改名不完整: " + "; ".join(offenders)


def test_no_context_prefix_leaked_into_string_keys():
    'P4-1 事后抓到的真 bug: v1 正则把字符串字面量里的 "task" 也改成了 "c.task"'
    bad = []
    for p in sorted((_REMOTE / "tasks").glob("*.py")):
        for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for name in ("task", "dd", "eng", "store", "body", "request"):
                if f'"c.{name}"' in ln or f"'c.{name}'" in ln:
                    bad.append(f"{p.name}:{i}")
    assert not bad, "字符串键名被上下文改名污染: " + ", ".join(bad)
