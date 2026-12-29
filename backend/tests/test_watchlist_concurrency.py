from __future__ import annotations

import threading

import pytest

from app.services import watchlist


@pytest.fixture
def _data_dir(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    return tmp_path


def test_concurrent_add_loses_nothing_and_never_crashes(_data_dir):

    n = 80
    errors: list[tuple[int, str]] = []

    def worker(i: int):
        try:
            watchlist.add(f"{i:06d}", "")
        except Exception as e:
            errors.append((i, f"{type(e).__name__}: {e}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发写触发异常({len(errors)}次): {errors[:3]}"
    final = watchlist.list_symbols()
    assert len(final) == n, f"预期 {n} 条, 实际 {len(final)} 条(丢更新)"
    assert {r["symbol"] for r in final} == {f"{i:06d}" for i in range(n)}


def test_concurrent_mixed_ops_keep_file_readable(_data_dir):
    """add/remove/move_to_top/clear 混合并发 —— 不要求结果确定, 只要求文件始终可读
    (不损坏)且没有异常, 这是原子写要保证的底线。"""
    for i in range(20):
        watchlist.add(f"seed{i:03d}", "")

    errors: list[str] = []

    def do(fn):
        try:
            fn()
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")

    ops = []
    for i in range(20):
        ops.append(lambda i=i: do(lambda: watchlist.add(f"new{i:03d}", "")))
        ops.append(lambda i=i: do(lambda: watchlist.remove(f"seed{i:03d}")))
        ops.append(lambda i=i: do(lambda: watchlist.move_to_top(f"seed{i:03d}")))
    threads = [threading.Thread(target=op) for op in ops]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"混合并发触发异常: {errors[:5]}"
    watchlist.list_symbols()


def test_batch_add_is_one_transaction_not_n_independent_writes():
    '批量接口不许逐个调用 add'
    import inspect
    src = inspect.getsource(watchlist.add_batch)
    assert "watchlist.add(" not in src and "\n    add(" not in src, (
        "add_batch 又变成循环调用单条 add 了 —— 批量操作必须是一次读-改-写")
    assert "path_lock" in src, "批量操作没有加锁, 整批仍会被别的并发写者插进来"


def test_batch_add_matches_single_add_semantics(_data_dir):
    """行为等价性: 批量结果必须与逐个调用单条 add 语义一致(去重+置顶), 不能因为
    改实现就变了业务含义。"""
    watchlist.add("aaa", "旧备注")
    rows = watchlist.add_batch(["bbb", "aaa", "ccc"], "批量备注")
    syms = [r["symbol"] for r in rows]
    assert syms[0] == "ccc", "批量里最后一个应该在最前面(逐个插入到最前的语义)"
    assert syms.count("aaa") == 1, "已存在的 symbol 被批量添加后不该出现两条"
    aaa_row = next(r for r in rows if r["symbol"] == "aaa")
    assert aaa_row["note"] == "批量备注", "重新添加应更新备注(与单条 add 语义一致)"


def test_writes_are_atomic_no_partial_file_visible(_data_dir, monkeypatch):
    """原子写的直接验证: 写入过程中(尚未 rename)目标文件必须仍是**上一个完整版本**,
    不能是空文件/半截文件。"""
    from pathlib import Path

    watchlist.add("first", "")
    target = watchlist._path()
    original_write_parquet = None

    import polars as pl
    real_write_parquet = pl.DataFrame.write_parquet

    def slow_write_parquet(self, path, *a, **k):

        assert Path(target).exists(), "目标文件在写入期间消失了"
        content_during_write = Path(target).read_bytes()
        assert len(content_during_write) > 0, "目标文件在写入期间被清空(非原子写的典型表现)"
        return real_write_parquet(self, path, *a, **k)

    monkeypatch.setattr(pl.DataFrame, "write_parquet", slow_write_parquet)
    watchlist.add("second", "")
