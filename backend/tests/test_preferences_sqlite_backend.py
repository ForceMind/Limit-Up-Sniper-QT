from __future__ import annotations

import multiprocessing as mp
import os
import threading

import pytest

from app.services import preferences


@pytest.fixture(autouse=True)
def _sqlite_backend(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    yield


def test_sqlite_backend_writes_db_not_file():
    preferences.save({"a": 1})
    from app.config import settings
    assert not (settings.data_dir / "user_data" / "preferences.json").exists()
    assert preferences.load()["a"] == 1


def test_concurrent_threads_do_not_lose_updates_under_sqlite():
    """同进程 40 线程各写各的 key, sqlite 后端下也不能丢(不止 json 后端安全)。"""
    n = 40
    errors: list[BaseException] = []
    start = threading.Barrier(n)

    def worker(i: int) -> None:
        try:
            start.wait(timeout=10)
            preferences.save({f"k{i}": i})
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors, f"并发写抛异常: {errors[:3]}"

    final = preferences.load()
    missing = [i for i in range(n) if final.get(f"k{i}") != i]
    assert not missing, f"丢更新: {len(missing)}/{n} 个 key 不见了, 例如 {missing[:5]}"


def test_mutation_without_retry_would_lose_updates_on_conflict():
    """变异: 把 save() 打回"冲突即失败, 不重试"(paper_account 那种策略) → 高并发
    下必然有一部分 key 因为 DocConflict 直接异常退出、从未写入, 证明重试真的
    在起作用, 不是摆设。"""
    from app.services import doc_store

    def _no_retry_save(updates: dict) -> dict:
        current, rev = doc_store.sqlite_load(preferences._data_dir(),
                                             preferences._DOC_NS, preferences._DOC_KEY)
        current = dict(current or {})
        current.update(updates)
        doc_store.sqlite_save(preferences._data_dir(), preferences._DOC_NS,
                              preferences._DOC_KEY, current, rev)
        return current

    n = 40
    errors: list[BaseException] = []
    start = threading.Barrier(n)

    def worker(i: int) -> None:
        try:
            start.wait(timeout=10)
            _no_retry_save({f"k{i}": i})
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert errors, "还原的无重试实现必须在高并发下产生 DocConflict, 否则本用例没测到点子上"
    final = preferences.load()
    missing = [i for i in range(n) if final.get(f"k{i}") != i]
    assert missing, "无重试版本必须真的丢一些 key, 证明重试(而非其它因素)防住了这个问题"


def _writer_worker(data_dir: str, tag: str, n_keys: int, barrier, result_queue) -> None:
    try:
        os.environ["DOC_STORE_BACKEND"] = "sqlite"
        from app.config import settings
        settings.data_dir = __import__("pathlib").Path(data_dir)
        from app.services import preferences as prefs

        barrier.wait()
        for i in range(n_keys):
            prefs.save({f"{tag}-{i}": i})
        result_queue.put(("ok",))
    except Exception as e:
        import traceback
        result_queue.put(("crash", str(e), traceback.format_exc()))


def test_two_real_processes_do_not_lose_updates(tmp_path):
    '两个真实 OS 进程各写各的 40 个 key, 全部 80 个都必须完整落盘'
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q1, q2 = ctx.Queue(), ctx.Queue()
    n = 40

    p1 = ctx.Process(target=_writer_worker, args=(str(tmp_path), "p1", n, barrier, q1))
    p2 = ctx.Process(target=_writer_worker, args=(str(tmp_path), "p2", n, barrier, q2))
    p1.start()
    p2.start()

    def _collect(q, tag):
        try:
            result = q.get(timeout=30)
        except Exception:
            raise AssertionError(f"{tag} 在30秒内没有任何结果") from None
        assert result[0] == "ok", f"{tag} 子进程崩溃: {result[1:]}"

    _collect(q1, "p1")
    _collect(q2, "p2")
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0

    os.environ["DOC_STORE_BACKEND"] = "sqlite"
    from app.services import doc_store
    payload, _rev = doc_store.sqlite_load(tmp_path, "preferences", "global")
    del os.environ["DOC_STORE_BACKEND"]

    assert payload is not None
    missing = [f"{tag}-{i}" for tag in ("p1", "p2") for i in range(n)
              if payload.get(f"{tag}-{i}") != i]
    assert not missing, f"跨进程丢更新: {len(missing)}/{2 * n} 个 key, 例如 {missing[:5]}"
