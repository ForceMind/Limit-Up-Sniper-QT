'news.parquet 原子写 + 损坏自愈回归测试'
from __future__ import annotations

import polars as pl


def test_sync_news_self_heals_corrupt_file(tmp_path, monkeypatch):
    """增量存储架构(梳理P2): archive 损坏时 sync 仍成功(新数据进 delta), archive
    损坏的自愈搬到 load_news/compact 层(_safe_read 备份.corrupt当空)。数据不丢。"""
    import app.services.news_sync as ns
    monkeypatch.setattr(ns, "fetch_all_sources", lambda pages=2: pl.DataFrame({
        "id": ["n1", "n2"],
        "time": ["2026-07-08 09:00", "2026-07-08 09:01"],
        "title": ["a", "b"],
    }))
    nd = tmp_path / "news"
    nd.mkdir(parents=True)

    (nd / "news.parquet").write_bytes(b"corrupt_not_a_real_parquet")

    n = ns.sync_news(str(tmp_path))
    assert n == 2, "损坏 archive 不应让同步崩溃(新数据进 delta)"

    all_news = ns.load_news(str(tmp_path))
    assert all_news.height == 2 and set(all_news["id"].to_list()) == {"n1", "n2"}
    assert (nd / "news.parquet.corrupt").exists(), "损坏 archive 备份为.corrupt(留待恢复), 不销毁"
    assert not (nd / "news_delta.parquet.tmp").exists()
