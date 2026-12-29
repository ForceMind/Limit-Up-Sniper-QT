'模型库并发正确性'
from __future__ import annotations

import json
import threading
import time

import pytest

from app.services.quant_models import (
    Genome,
    ModelStore,
    ModelVersionConflict,
    QuantModel,
    is_model_trading,
)


@pytest.fixture()
def store(tmp_path) -> ModelStore:
    return ModelStore(str(tmp_path))


def _mk(mid: str = "m_t", name: str = "测试模型", **kw) -> QuantModel:
    return QuantModel(id=mid, name=name, source="evolution",
                      genome=Genome(strategy_id="bar_nn", params={"in_rank": 7}), **kw)


def test_long_backtest_must_not_roll_back_manual_archive(store):

    store.save(_mk(status="running", listed=False))


    long_task = store.get("m_t")
    assert long_task.status == "running"


    manual = store.get("m_t")
    manual.status = "archived"
    manual.listed = False
    store.save(manual)


    long_task.metrics.sharpe = 2.31
    with pytest.raises(ModelVersionConflict):
        store.save(long_task)

    after = store.get("m_t")
    assert after.status == "archived", "归档被长任务回滚了(丢失更新)"
    assert is_model_trading(after) is False, "模型会重新参与自动交易并真的下单"


def test_conflict_is_detected_even_within_the_same_second(store):
    '版本不能只靠 `updated_at`'
    store.save(_mk(status="running"))
    a = store.get("m_t")
    b = store.get("m_t")
    b.note = "别人先写了"
    store.save(b)
    a.note = "我拿陈旧对象覆盖"
    with pytest.raises(ModelVersionConflict):
        store.save(a)
    assert store.get("m_t").note == "别人先写了"


def test_consecutive_saves_of_same_object_ok(store):
    """save() 之后对象版本要跟着更新, 否则"存一次就再也存不进去"。"""
    m = _mk()
    store.save(m)
    m.metrics.sharpe = 1.0
    store.save(m)
    m.metrics.sharpe = 2.0
    store.save(m)
    assert store.get("m_t").metrics.sharpe == 2.0


def test_conflict_when_model_deleted_midway(store):
    """载入后模型被删 → 再 save 等于**复活**它, 同样算冲突。"""
    store.save(_mk())
    held = store.get("m_t")
    store.delete("m_t")
    with pytest.raises(ModelVersionConflict):
        store.save(held)
    assert store.get("m_t") is None


def test_delete_during_save_write_window_does_not_resurrect(store, monkeypatch):

    import app.services.quant_models as qm

    store.save(_mk(status="active", listed=True))
    held = store.get("m_t")

    write_may_proceed = threading.Event()
    writer_inside_lock = threading.Event()
    orig_write = qm._atomic_write_text

    def blocking_write(p, text):
        writer_inside_lock.set()
        write_may_proceed.wait(timeout=5)
        orig_write(p, text)

    monkeypatch.setattr(qm, "_atomic_write_text", blocking_write)

    held.metrics.sharpe = 2.31
    result: dict = {}

    def do_save():
        try:
            store.save(held)
            result["save"] = "ok"
        except ModelVersionConflict:
            result["save"] = "conflict"

    t = threading.Thread(target=do_save)
    t.start()
    assert writer_inside_lock.wait(timeout=5), "save 没有在预期时间内进入写入阶段"

    delete_result: dict = {}

    def do_delete():
        delete_result["ok"] = store.delete("m_t")

    d = threading.Thread(target=do_delete)
    d.start()
    time.sleep(0.3)
    delete_finished_before_write_released = not d.is_alive()

    write_may_proceed.set()
    t.join(timeout=5)
    d.join(timeout=5)

    assert not delete_finished_before_write_released, (
        "delete() 在 save() 持锁写入期间就完成了 —— 说明两者没有互斥, "
        "复活漏洞仍然存在(delete 必须等 save 释放锁才能拿到执行机会)")


    assert delete_result["ok"] is True
    assert store.get("m_t") is None, "模型复活了"


def test_list_loaded_models_also_carry_version(store):
    """`remote.backtest_zero` 的对象来自 `store.list()`(不是 get), 版本必须一样跟着走
    —— 那正是跨度**分钟~数十分钟**、最危险的那条路。"""
    store.save(_mk("m_a", status="running"))
    held = next(m for m in store.list() if m.id == "m_a")

    other = store.get("m_a")
    other.status = "archived"
    other.listed = False
    store.save(other)

    held.metrics.sharpe = 9.9
    with pytest.raises(ModelVersionConflict):
        store.save(held)
    assert store.get("m_a").status == "archived"


def test_update_metrics_merges_into_current_and_never_touches_status(store):
    """窄接口 = 内部重读 + 只合并本次算出的字段(metrics/window/note/curve)。

    这才是回测调用方要的语义: 我算出了新指标, 但我对模型这几分钟里的**上下架状态**
    一无所知, 不该替它做决定。
    """
    store.save(_mk(status="running", listed=True, note="原说明"))

    stale = store.get("m_t")
    manual = store.get("m_t")
    manual.status = "archived"
    manual.listed = False
    store.save(manual)

    stale.metrics.sharpe = 2.31
    stale.metrics.n_trades = 88
    stale.window = {"start": "2025-08-01", "end": "2026-08-01"}
    stale.note = "回测耗时 1234ms · 88 笔"
    stale.backtest_curve = [{"date": f"2026-07-{d:02d}", "equity": 1000.0 + d}
                            for d in range(1, 6)]
    merged = store.update_metrics("m_t", stale)

    assert merged is not None
    assert merged.metrics.sharpe == 2.31 and merged.metrics.n_trades == 88
    assert merged.window["start"] == "2025-08-01"
    assert merged.note.startswith("回测耗时")
    assert len(merged.backtest_curve) == 5
    assert merged.status == "archived" and merged.listed is False
    assert is_model_trading(merged) is False

    on_disk = store.get("m_t")
    assert on_disk.status == "archived" and on_disk.metrics.sharpe == 2.31


def test_update_metrics_returns_none_when_model_gone(store):
    """模型在回测期间被删掉 → 不复活它, 如实返回 None 让调用方给 404。"""
    store.save(_mk())
    stale = store.get("m_t")
    store.delete("m_t")
    assert store.update_metrics("m_t", stale) is None
    assert store.get("m_t") is None


def test_update_metrics_survives_a_racing_writer(store):
    """窄接口内部是"重读→合并→save", 中间仍可能被抢 —— 冲突时重试(合并是字段级的,
    重试语义安全), 不能把回测结果直接丢掉。"""
    store.save(_mk(status="running"))
    stale = store.get("m_t")
    stale.metrics.sharpe = 3.14

    orig_get = store.get
    calls = {"n": 0}

    def racing_get(model_id):
        m = orig_get(model_id)
        calls["n"] += 1
        if calls["n"] == 1:
            other = orig_get(model_id)
            other.status = "archived"
            other.listed = False
            ModelStore.save(store, other)
        return m

    store.get = racing_get             # type: ignore[method-assign]
    try:
        merged = store.update_metrics("m_t", stale)
    finally:
        store.get = orig_get           # type: ignore[method-assign]

    assert merged is not None and merged.metrics.sharpe == 3.14
    assert calls["n"] > 1, "冲突后没有重试(回测结果本会被静默丢弃)"
    assert store.get("m_t").status == "archived"


def test_explicit_replace_still_overwrites_status_and_listed(store):
    '`import overwrite=true` 造的模型来自 `QuantModel.from_json`(没有载入版本),'
    live = _mk("m_x", "正在跑的", status="active", listed=True)
    live.metrics.n_trades = 42
    store.save(live)

    restored = QuantModel.from_json(_mk("m_x", "备份里的", status="candidate",
                                        listed=False).to_json())
    store.save(restored)

    got = store.get("m_x")
    assert got.name == "备份里的"
    assert got.status == "candidate" and got.listed is False


_RACE_SECONDS = 3.0


def test_list_never_drops_models_under_concurrent_writes(store):
    '3 写 3 读: 任何一次 list() 都必须看得见全部 6 个模型'
    ids = [f"m_{i}" for i in range(6)]
    for mid in ids:
        store.save(_mk(mid, f"模型{mid}", listed=True, status="active"))

    stop = threading.Event()
    losses: list[int] = []
    reads = {"n": 0}
    errors: list[str] = []

    def writer(mid: str):
        while not stop.is_set():
            try:
                m = store.get(mid)
                if m is None:
                    errors.append(f"get({mid}) 返回 None")
                    continue
                m.metrics.sharpe = round(time.time() % 10, 4)
                m.backtest_curve = [{"date": f"2026-07-{d:02d}", "equity": 1000.0 + d}
                                    for d in range(1, 25)]
                store.save(m)
            except ModelVersionConflict:
                continue
            except Exception as e:
                errors.append(f"writer {mid}: {type(e).__name__}: {e}")

    def reader():
        while not stop.is_set():
            got = {m.id for m in store.list()}
            reads["n"] += 1
            missing = set(ids) - got
            if missing:
                losses.append(len(missing))

    threads = [threading.Thread(target=writer, args=(ids[i],), daemon=True)
               for i in range(3)]
    threads += [threading.Thread(target=reader, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(_RACE_SECONDS)
    stop.set()
    for t in threads:
        t.join(timeout=10)

    assert reads["n"] > 20, f"读次数太少({reads['n']}), 这轮没真正跑起来"
    assert not errors, errors[:5]
    assert not losses, (
        f"{len(losses)}/{reads['n']} 次 list() 漏了模型(最多一次漏 {max(losses)} 个)")


def test_concurrent_writes_leave_no_tmp_residue_and_valid_json(store):
    '原子写的副作用检查: 临时文件不能留下, 落盘的永远是完整合法 JSON'
    store.save(_mk("m_a", listed=True))
    stop = threading.Event()

    def writer(tag: float):
        while not stop.is_set():
            try:
                m = store.get("m_a")
                m.metrics.sharpe = tag
                store.save(m)
            except ModelVersionConflict:
                continue

    ts = [threading.Thread(target=writer, args=(float(i),), daemon=True) for i in range(4)]
    for t in ts:
        t.start()
    time.sleep(1.5)
    stop.set()
    for t in ts:
        t.join(timeout=10)

    assert list(store.dir.glob("*.tmp")) == [], "留下了临时文件残留"
    raw = (store.dir / "m_a.json").read_text(encoding="utf-8")
    assert json.loads(raw)["id"] == "m_a"


def test_pbo_string_rejected():
    """`pbo=m.get("pbo")` 裸取值 → 字符串能落进模型, 破坏按 pbo 的排序比较
    (`"abc" < 0.5` 在 py3 直接 TypeError)。"""
    with pytest.raises(ValueError):
        QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s"},
                              "metrics": {"pbo": "abc"}})


@pytest.mark.parametrize("bad", ["Infinity", "NaN"])
def test_pbo_nonfinite_string_rejected(bad):
    with pytest.raises(ValueError):
        QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s"},
                              "metrics": {"pbo": bad}})


def test_pbo_none_preserved_and_numeric_coerced():
    """None 是合法值(播种模型算不出 PBO), 不能被 float() 变成 0.0 —— 0.0 的语义是
    "完全不过拟合", 与"没算过"是两回事。"""
    assert QuantModel.from_json(
        {"id": "m_t", "genome": {"strategy_id": "s"}}).metrics.pbo is None
    m = QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s"},
                              "metrics": {"pbo": "0.33", "pbo_overfit": 1}})
    assert m.metrics.pbo == 0.33 and isinstance(m.metrics.pbo, float)
    assert m.metrics.pbo_overfit is True
