'新闻增量存储回归(梳理P2): archive + delta, 每tick只写小delta, compaction合并'
from __future__ import annotations

import polars as pl

from app.services import news_sync as ns


def _seed_archive(tmp_path, rows):
    (tmp_path / "news").mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(tmp_path / "news" / "news.parquet")


def _fetch(rows):
    return lambda: pl.DataFrame(rows) if rows else pl.DataFrame()


def test_sync_writes_delta_not_archive(tmp_path, monkeypatch):
    """sync 只写 delta, 不动 archive(21万行不重写)。"""
    archive_rows = [{"id": f"a{i}", "time": "2026-07-01 09:00:00", "title": "old",
                     "content": "", "source": "em"} for i in range(100)]
    _seed_archive(tmp_path, archive_rows)
    arch = tmp_path / "news" / "news.parquet"
    mtime0 = arch.stat().st_mtime_ns

    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "new1", "time": "2026-07-20 10:00:00",
                                 "title": "新", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))

    assert (tmp_path / "news" / "news_delta.parquet").exists(), "应写 delta"
    assert arch.stat().st_mtime_ns == mtime0, "archive 不应被 sync 触碰"

    all_news = ns.load_news(str(tmp_path))
    assert all_news.height == 101
    assert "new1" in all_news["id"].to_list()


def test_load_news_dedup_archive_wins(tmp_path, monkeypatch):
    """archive 与 delta 有同 id → 去重, archive 版本胜出(keep=first)。"""
    _seed_archive(tmp_path, [{"id": "x", "time": "2026-07-01 09:00:00",
                              "title": "archive版", "content": "", "source": "em"}])
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "x", "time": "2026-07-20 10:00:00",
                                 "title": "delta版", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))
    all_news = ns.load_news(str(tmp_path))
    assert all_news.height == 1
    assert all_news.filter(pl.col("id") == "x")["title"][0] == "archive版"


def test_compaction_merges_and_clears_delta(tmp_path, monkeypatch):
    _seed_archive(tmp_path, [{"id": "a1", "time": "2026-07-01 09:00:00",
                              "title": "old", "content": "", "source": "em"}])
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "b1", "time": "2026-07-20 10:00:00",
                                 "title": "新", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))
    assert (tmp_path / "news" / "news_delta.parquet").exists()

    total = ns.compact_news(str(tmp_path))
    assert total == 2
    assert not (tmp_path / "news" / "news_delta.parquet").exists(), "compaction 后 delta 清空"

    arch = pl.read_parquet(tmp_path / "news" / "news.parquet")
    assert set(arch["id"].to_list()) == {"a1", "b1"}
    assert ns.load_news(str(tmp_path)).height == 2


def test_compaction_never_loses_archive_rows(tmp_path, monkeypatch):
    """加法式核心: compaction 绝不删 archive 已有记录(哪怕 delta 为空)。"""
    _seed_archive(tmp_path, [{"id": f"a{i}", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"} for i in range(50)])
    ns.compact_news(str(tmp_path))
    assert pl.read_parquet(tmp_path / "news" / "news.parquet").height == 50


def test_corrupt_delta_self_heals(tmp_path, monkeypatch):
    """delta 损坏 → 当空处理(不阻断), archive 仍完整。"""
    _seed_archive(tmp_path, [{"id": "a1", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"}])
    (tmp_path / "news" / "news_delta.parquet").write_bytes(b"garbage not parquet")
    out = ns.load_news(str(tmp_path))
    assert out.height == 1 and out["id"][0] == "a1", "损坏 delta 不影响 archive 读取"
    assert (tmp_path / "news" / "news_delta.parquet.corrupt").exists()


def test_delta_accumulates_across_syncs(tmp_path, monkeypatch):
    """多次 sync: delta 累积不覆盖(第二次 sync 不丢第一次的新闻)。"""
    _seed_archive(tmp_path, [{"id": "a1", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"}])
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "n1", "time": "2026-07-20 10:00:00",
                                 "title": "t1", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "n2", "time": "2026-07-20 10:03:00",
                                 "title": "t2", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))
    all_ids = set(ns.load_news(str(tmp_path))["id"].to_list())
    assert all_ids == {"a1", "n1", "n2"}, "两次 sync 的新闻都在, 无覆盖丢失"


def test_concurrent_sync_compact_no_loss(tmp_path, monkeypatch):
    '评审R6 #2: sync 与 compact 并发不丢新闻(锁保证 read-modify-write-delete 原子)'
    import threading
    _seed_archive(tmp_path, [{"id": "arch", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"}])
    errs = []
    barrier = threading.Barrier(16)

    def _worker(i):
        barrier.wait()
        try:
            if i % 4 == 0:
                ns.compact_news(str(tmp_path))
            else:
                monkeypatch_fetch = [{"id": f"n{i}", "time": f"2026-07-20 10:{i:02d}:00",
                                      "title": f"t{i}", "content": "", "source": "cls"}]

                _sync_with_rows(str(tmp_path), monkeypatch_fetch)
        except Exception as e:
            errs.append(repr(e))

    ts = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, errs[:3]
    ids = set(ns.load_news(str(tmp_path))["id"].to_list())

    expected = {"arch"} | {f"n{i}" for i in range(16) if i % 4 != 0}
    assert expected.issubset(ids), f"丢失: {expected - ids}"


def _sync_with_rows(data_dir, rows):
    '测试辅助: 用固定 rows 跑一次 sync'
    ns.sync_news(data_dir, rows=rows)


def test_unique_tmp_name(tmp_path, monkeypatch):
    """评审R6 #2: 原子写用唯一 tmp 名(非固定 .parquet.tmp), 并发不撞。"""
    _seed_archive(tmp_path, [{"id": "a1", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"}])
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "n1", "time": "2026-07-20 10:00:00",
                                 "title": "t", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))

    assert not (tmp_path / "news" / "news_delta.parquet.tmp").exists()
    assert not list((tmp_path / "news").glob("*.tmp"))


def test_empty_fetch_preserves_data(tmp_path, monkeypatch):

    _seed_archive(tmp_path, [{"id": "a1", "time": "2026-07-01 09:00:00",
                              "title": "x", "content": "", "source": "em"}])
    monkeypatch.setattr(ns, "fetch_all_sources", _fetch([]))
    assert ns.sync_news(str(tmp_path)) == 0
    assert ns.load_news(str(tmp_path)).height == 1
    assert not (tmp_path / "news" / "news_delta.parquet").exists()


def test_e2e_sync_delta_visible_to_ai_before_compaction(tmp_path, monkeypatch):
    """端到端(评审R6 #5): sync写delta → load_news立即可见 → AI积压分析读到新delta新闻
    (不必等compaction)。修复前 AI 只读 archive, 新新闻要等compaction才分析。"""
    import polars as pl

    from app.services import news_ai


    _seed_archive(tmp_path, [{"id": "old1", "time": "2026-07-01 09:00:00",
                              "title": "旧", "content": "", "source": "em"}])
    (tmp_path / "news" / "news_ai.parquet")
    monkeypatch.setattr(ns, "fetch_all_sources",
                        _fetch([{"id": "new1", "time": "2026-07-20 10:00:00",
                                 "title": "新利好", "content": "", "source": "cls"}]))
    ns.sync_news(str(tmp_path))

    assert (tmp_path / "news" / "news_delta.parquet").exists()
    assert pl.read_parquet(tmp_path / "news" / "news.parquet").height == 1


    seen_ids = {}
    async def _fake_batch(pending):
        seen_ids["ids"] = {p["id"] for p in pending}
        return []
    monkeypatch.setattr(news_ai, "analyze_news_batch", _fake_batch)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    news_ai.run_backlog_analysis(str(tmp_path), max_batches=1)
    assert "new1" in seen_ids.get("ids", set()), "AI 未看到 delta 新新闻 = #5 未修(只读archive)"
