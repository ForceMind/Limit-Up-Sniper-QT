from __future__ import annotations

import multiprocessing as mp
import os

import pytest

from app.services.quant_models import (
    Genome,
    ModelStore,
    ModelVersionConflict,
    QuantModel,
    is_model_trading,
)


@pytest.fixture(autouse=True)
def _sqlite_backend(monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")


@pytest.fixture()
def store(tmp_path) -> ModelStore:
    return ModelStore(str(tmp_path))


def _mk(mid: str = "m_t", name: str = "测试模型", **kw) -> QuantModel:
    return QuantModel(id=mid, name=name, source="evolution",
                      genome=Genome(strategy_id="bar_nn", params={"in_rank": 7}), **kw)


def test_sqlite_backend_writes_db_not_file(tmp_path, store):
    store.save(_mk())
    assert not (tmp_path / "models" / "m_t.json").exists()
    assert store.get("m_t").id == "m_t"


def test_long_backtest_must_not_roll_back_manual_archive(store):
    """与 json 分支同一场景: 长任务陈旧对象覆盖必须被拒, 不能把人工归档滚回去。"""
    store.save(_mk(status="running", listed=False))
    long_task = store.get("m_t")
    manual = store.get("m_t")
    manual.status = "archived"
    manual.listed = False
    store.save(manual)

    long_task.metrics.sharpe = 2.31
    with pytest.raises(ModelVersionConflict):
        store.save(long_task)

    after = store.get("m_t")
    assert after.status == "archived", "归档被长任务回滚了(丢失更新)"
    assert is_model_trading(after) is False


def test_conflict_when_model_deleted_midway(store):
    """载入后模型被删 → 再 save 等于复活它, 同样算冲突(UPDATE 影响0行, DocConflict)。"""
    store.save(_mk())
    held = store.get("m_t")
    store.delete("m_t")
    with pytest.raises(ModelVersionConflict):
        store.save(held)
    assert store.get("m_t") is None


def test_list_loaded_models_also_carry_version(store):
    """`store.list()` 拿到的对象必须跟着带 rev, 之后单独 save 其中一个要能正确 CAS。"""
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


def test_explicit_replace_still_overwrites_status_and_listed(store):
    """`QuantModel.from_json` 造的对象(备份恢复)没有载入版本, 必须能整体替换,
    包括 status/listed, 且不管目标是否已存在。"""
    live = _mk("m_x", "正在跑的", status="active", listed=True)
    live.metrics.n_trades = 42
    store.save(live)

    restored = QuantModel.from_json(_mk("m_x", "备份里的", status="candidate",
                                        listed=False).to_json())
    store.save(restored)

    got = store.get("m_x")
    assert got.name == "备份里的"
    assert got.status == "candidate" and got.listed is False


def test_explicit_replace_works_on_brand_new_id_too(store):
    """显式替换旁路对**从未存在过**的 id 也要能成功(doc_store rev=0 的
    INSERT 语义与"文档已存在则拒绝"不冲突——这里验证的是"新建"分支)。"""
    fresh = QuantModel.from_json(_mk("m_new", "全新模型").to_json())
    store.save(fresh)
    assert store.get("m_new").name == "全新模型"


def test_update_metrics_merges_and_survives_racing_writer(store):
    """窄接口冲突时重试(合并是字段级的, 重试语义安全), 不能把回测结果丢掉。"""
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

    store.get = racing_get   # type: ignore[method-assign]
    try:
        merged = store.update_metrics("m_t", stale)
    finally:
        store.get = orig_get   # type: ignore[method-assign]

    assert merged is not None and merged.metrics.sharpe == 3.14
    assert calls["n"] > 1, "冲突后没有重试(回测结果本会被静默丢弃)"
    assert store.get("m_t").status == "archived"


def test_mutation_ignoring_expected_rev_would_resurrect_deleted_model(store):
    '变异: 把 CAS 分支打回"永远走显式替换"(等价于删掉 expected_rev 检查) →'
    from app.services import doc_store

    store.save(_mk())
    held = store.get("m_t")
    store.delete("m_t")

    def _always_force_replace(model):
        payload = model.to_json()
        payload["updated_at"] = "2026-01-01T00:00:00"
        _cur, rev = doc_store.sqlite_load(store.dir.parent, "quant_model", model.id)
        doc_store.sqlite_save(store.dir.parent, "quant_model", model.id, payload, rev)

    _always_force_replace(held)
    assert store.get("m_t") is not None, "还原的无CAS实现必须复现复活, 否则本用例没测到点子上"

    store.delete("m_t")
    store.save(_mk())
    held2 = store.get("m_t")
    store.delete("m_t")
    with pytest.raises(ModelVersionConflict):
        store.save(held2)
    assert store.get("m_t") is None


def _model_worker(data_dir: str, tag: str, n_rounds: int, barrier, result_queue) -> None:
    """真实子进程: 反复"get→改一个字段→save", 模拟长任务读改写循环。"""
    try:
        os.environ["DOC_STORE_BACKEND"] = "sqlite"
        from app.services.quant_models import ModelStore, ModelVersionConflict

        store = ModelStore(data_dir)
        barrier.wait()
        ok, conflicts = 0, 0
        for i in range(n_rounds):
            m = store.get("m_shared")
            if m is None:
                continue
            m.metrics.sharpe = round(hash(f"{tag}-{i}") % 1000 / 100, 2)
            try:
                store.save(m)
                ok += 1
            except ModelVersionConflict:
                conflicts += 1
        result_queue.put(("ok", ok, conflicts))
    except Exception as e:
        import traceback
        result_queue.put(("crash", str(e), traceback.format_exc()))


def test_two_real_processes_do_not_silently_lose_saves(tmp_path):
    '两个真实 OS 进程各自跑"读→改→存"循环: 每次 save() 要么真的成功落盘'
    os.environ["DOC_STORE_BACKEND"] = "sqlite"
    from app.services.quant_models import ModelStore
    ModelStore(str(tmp_path)).save(_mk("m_shared", "共享模型"))
    del os.environ["DOC_STORE_BACKEND"]

    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q1, q2 = ctx.Queue(), ctx.Queue()
    n = 20

    p1 = ctx.Process(target=_model_worker, args=(str(tmp_path), "p1", n, barrier, q1))
    p2 = ctx.Process(target=_model_worker, args=(str(tmp_path), "p2", n, barrier, q2))
    p1.start()
    p2.start()

    def _collect(q, tag):
        try:
            result = q.get(timeout=30)
        except Exception:
            raise AssertionError(f"{tag} 在30秒内没有任何结果") from None
        assert result[0] == "ok", f"{tag} 子进程崩溃: {result[1:]}"
        return result[1], result[2]

    ok1, conf1 = _collect(q1, "p1")
    ok2, conf2 = _collect(q2, "p2")
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0
    assert ok1 > 0 and ok2 > 0, "两个进程都至少要成功过一次, 否则测试没有真正触发并发写"


    os.environ["DOC_STORE_BACKEND"] = "sqlite"
    from app.services import doc_store
    final = ModelStore(str(tmp_path)).get("m_shared")
    _payload, final_rev = doc_store.sqlite_load(tmp_path, "quant_model", "m_shared")
    del os.environ["DOC_STORE_BACKEND"]
    assert final is not None, "共享模型不该在这个过程中消失"
    assert final_rev == 1 + ok1 + ok2, (
        f"rev 对不上: 预期 1(初始) + {ok1}(p1成功) + {ok2}(p2成功) = {1 + ok1 + ok2}, "
        f"实际 {final_rev} —— 有成功的 save() 没有真正独立地生效, 是静默丢失")
