from __future__ import annotations

import multiprocessing as mp
import os

import pytest

from app.services import doc_store
from app.services.model_runner import (
    load_follows,
    load_follows_for_update,
    save_follows,
)


@pytest.fixture(autouse=True)
def _sqlite_backend(monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")


def test_sqlite_backend_writes_db_not_file(tmp_path):
    save_follows(tmp_path, {"alice": {"model_id": "m1"}}, 0)
    assert not (tmp_path / "follows.json").exists()
    assert load_follows(tmp_path) == {"alice": {"model_id": "m1"}}


def test_stale_rev_refuses_to_overwrite(tmp_path):
    """两次基于同一个旧 rev 的读-改-写, 第二次必须失败, 不能覆盖第一次的改动
    (这正是 `_FOLLOW_LOCK` 跨进程失效时唯一还在起作用的防线)。"""
    follows, rev = load_follows_for_update(tmp_path)
    assert follows == {} and rev == 0
    save_follows(tmp_path, {"alice": {"model_id": "m1"}}, rev)

    stale_follows, stale_rev = {"bob": {"model_id": "m2"}}, rev
    with pytest.raises(doc_store.DocConflict):
        save_follows(tmp_path, stale_follows, stale_rev)

    assert load_follows(tmp_path) == {"alice": {"model_id": "m1"}}, "冲突时不得覆盖别人的写"


def test_mutation_refetching_fresh_rev_would_defeat_conflict_detection(tmp_path):
    '变异: 一种看似"更保险"实则更危险的错法——写入前**重新查一次最新 rev**'
    save_follows(tmp_path, {"alice": {"model_id": "m1"}}, 0)
    follows_a, rev_a = load_follows_for_update(tmp_path)


    save_follows(tmp_path, {"alice": {"model_id": "m1"}, "bob": {"model_id": "m2"}}, rev_a)

    def _refetch_fresh_rev_before_write(data_dir, follows, rev):
        _current, fresh_rev = load_follows_for_update(data_dir)
        doc_store.sqlite_save(data_dir, "follows", "global", follows, fresh_rev)


    _refetch_fresh_rev_before_write(tmp_path, follows_a, rev_a)
    assert "bob" not in load_follows(tmp_path), (
        "还原的错误实现必须复现静默覆盖(bob 消失), 否则本用例没测到点子上")


    current, fresh_rev = load_follows_for_update(tmp_path)
    save_follows(tmp_path, {**current, "carol": {"model_id": "m3"}}, fresh_rev)
    with pytest.raises(doc_store.DocConflict):
        save_follows(tmp_path, follows_a, rev_a)
    assert "carol" in load_follows(tmp_path), "真实实现下, 过时rev必须被拒绝, 不能覆盖carol"


def _follow_worker(data_dir: str, tag: str, n_attempts: int, barrier, result_queue) -> None:
    try:
        os.environ["DOC_STORE_BACKEND"] = "sqlite"
        from app.services.model_runner import load_follows_for_update, save_follows

        barrier.wait()
        ok: list[str] = []
        for i in range(n_attempts):
            username = f"{tag}-{i}"
            follows, rev = load_follows_for_update(data_dir)
            follows[username] = {"model_id": "m1", "account_id": f"acc_{username}"}
            try:
                save_follows(data_dir, follows, rev)
                ok.append(username)
            except Exception:
                pass
        result_queue.put(("ok", ok))
    except Exception as e:
        import traceback
        result_queue.put(("crash", str(e), traceback.format_exc()))


def test_two_real_processes_never_lose_a_reported_follow(tmp_path):
    """两个真实 OS 进程各自并发 follow(读改写整份 follows), 每一笔被告知成功
    的关系都必须真的出现在最终的 follows 里(冲突允许失败, 不允许"说成功了
    但丢了")。"""
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q1, q2 = ctx.Queue(), ctx.Queue()
    n = 15

    p1 = ctx.Process(target=_follow_worker, args=(str(tmp_path), "p1", n, barrier, q1))
    p2 = ctx.Process(target=_follow_worker, args=(str(tmp_path), "p2", n, barrier, q2))
    p1.start()
    p2.start()

    def _collect(q, tag):
        try:
            result = q.get(timeout=30)
        except Exception:
            raise AssertionError(f"{tag} 在30秒内没有任何结果") from None
        assert result[0] == "ok", f"{tag} 子进程崩溃: {result[1:]}"
        return result[1]

    ok_p1 = _collect(q1, "p1")
    ok_p2 = _collect(q2, "p2")
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0

    reported_ok = set(ok_p1) | set(ok_p2)
    assert reported_ok, "两个进程一次都没成功, 测试没有实际触发并发写入路径"

    os.environ["DOC_STORE_BACKEND"] = "sqlite"
    final = load_follows(tmp_path)
    del os.environ["DOC_STORE_BACKEND"]

    missing = reported_ok - set(final.keys())
    assert not missing, (
        f"被告知成功但最终 follows 里找不到的关系: {missing} —— "
        f"fail-closed 设计下这应该绝不可能发生(冲突要么整批失败要么整批成功)")
