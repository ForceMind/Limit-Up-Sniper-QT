'远程任务注册表棘轮(P4-1 增量 A)'

import json
import pathlib
import re

import pytest

from app.api.remote import registry as reg

_REMOTE = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "remote"
_SNAP = pathlib.Path(__file__).resolve().parents[1] / "tests" / "snapshots"


def _branch_names() -> set[str]:
    """源码里真实存在的任务名: if 链 + tasks/ 包的 register(增量 B 起两种并存)。"""
    src = "\n".join(p.read_text(encoding="utf-8") for p in sorted(_REMOTE.rglob("*.py")))
    names = set(re.findall(r'task\s*==\s*"([a-z0-9_]+)"', src))
    for grp in re.findall(r'task\s+in\s*\(([^)]+)\)', src):
        names |= set(re.findall(r'"([a-z0-9_]+)"', grp))
    names |= set(re.findall(r'register\(\s*"([a-z0-9_]+)"', src))
    return names


def _snapshot_names() -> set[str]:
    return set(json.loads((_SNAP / "remote_tasks.json").read_text(encoding="utf-8")))


def test_registry_matches_source_branches():
    declared, actual = set(reg.known()), _branch_names()
    missing = sorted(actual - declared)
    extra = sorted(declared - actual)
    assert not missing, f"这些任务有实现但没在注册表表态(属性无从调度): {missing}"
    assert not extra, f"这些任务在注册表里声明了却没有实现: {extra}"


def test_registry_matches_snapshot():
    declared, snap = set(reg.known()), _snapshot_names()
    assert not (snap - declared), f"快照有、注册表没有: {sorted(snap - declared)}"
    assert not (declared - snap), f"注册表有、快照没有: {sorted(declared - snap)}"


def test_registry_is_nontrivial():
    """防"空注册表通过"(本仓踩过空集通过的坑)。"""
    assert len(reg.known()) >= 60, f"只有 {len(reg.known())} 个任务, 不像全量"


def test_every_task_declares_module_and_desc():
    bad = [s.name for s in reg.REGISTRY.values() if not s.module or not s.desc]
    assert not bad, f"这些任务没写 module/desc(增量 B 搬迁时会无从归类): {bad}"


def test_module_groups_cover_all_tasks():
    grouped = sum(len(v) for v in reg.by_module().values())
    assert grouped == len(reg.known())


def test_readonly_tasks_not_marked_writes():
    """desc 里自称"只读"的任务不能同时标 writes —— 声明自相矛盾比不声明更坏。"""
    liars = [s.name for s in reg.REGISTRY.values() if "只读" in s.desc and s.writes]
    assert not liars, f"这些任务 desc 说只读却标了 writes: {liars}"


def test_heavy_lock_table_is_subset_of_heavy():
    """真正上了独占锁的任务必须是注册表里 heavy 的子集(锁比声明多=声明漏了)。"""
    from app.api.remote.common import _HEAVY_LOCK_TASKS
    locked, heavy = set(_HEAVY_LOCK_TASKS), set(reg.heavy_tasks())
    assert locked <= heavy, f"上了锁却没声明 heavy: {sorted(locked - heavy)}"


def test_heavy_locks_derived_not_handwritten():
    """锁字典必须由 _HEAVY_LOCK_TASKS 派生 —— 手抄两份必然漂移。"""
    from app.api.remote.common import _HEAVY_DIAG_LOCKS, _HEAVY_LOCK_TASKS
    assert set(_HEAVY_DIAG_LOCKS) == set(_HEAVY_LOCK_TASKS)


def test_unknown_task_rejected_before_dispatch():
    """未知任务在进 if 链之前就拒绝, 不再一路穿过 57 个分支。"""
    src = (_REMOTE / "__init__.py").read_text(encoding="utf-8")
    i_guard = src.index("_reg.is_known(task)")
    i_body = src.index("def _run_task_body")
    assert i_guard < i_body, "未知任务拦截必须在 _run_task_body 之前"


def test_known_tasks_pass_the_guard():
    for name in ("probe", "data_status", "sync_pipeline", "nn_live_neurons_timeline"):
        assert reg.is_known(name)
    assert not reg.is_known("no_such_task")


def test_mutation_undeclared_branch_is_caught(monkeypatch):
    """变异: 源码多一个没声明的分支 → 三方一致棘轮必须红。"""
    fake = _branch_names() | {"sneaky_new_task"}
    monkeypatch.setattr(reg, "known", lambda: sorted(set(reg.REGISTRY)))
    missing = sorted(fake - set(reg.known()))
    assert missing == ["sneaky_new_task"], "检测器没抓到未声明分支 —— 棘轮是假的"


def test_mutation_registry_drift_from_snapshot():
    """变异: 注册表少一个任务 → 与快照比对必须红。"""
    shrunk = set(reg.known()) - {"probe"}
    assert _snapshot_names() - shrunk == {"probe"}


@pytest.mark.parametrize("attr", ["heavy_tasks", "writing_tasks"])
def test_attribute_queries_return_subsets(attr):
    got = set(getattr(reg, attr)())
    assert got <= set(reg.known()) and got, f"{attr}() 返回了空集或越界的名字"
