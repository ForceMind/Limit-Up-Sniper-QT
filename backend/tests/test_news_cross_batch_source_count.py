'跨批次(跨 tick)多源去重'
from __future__ import annotations

import polars as pl

from app.services import news_dedup, news_sync

CLS_TITLE = "财联社6月26日电，韩国总统李在明表示，到2030年培育5家市值达1万亿韩元的国防创新企业。"
EM_TITLE = "韩国总统李在明：到2030年培育5家市值达1万亿韩元的国防创新企业"
SINA_TITLE = "韩国总统李在明:到2030年培育5家市值达1万亿韩元的国防创新企业"


def _row(nid, t, title, source, content=""):
    return {"id": nid, "time": t, "title": title, "content": content, "source": source}


def _tick(tmp_path, *rows):
    """跑一轮同步(= 盘中一个 tick), 用 rows= 正经入口, 不碰模块全局。"""
    return news_sync.sync_news(str(tmp_path), rows=list(rows))


def _rows_by_id(tmp_path) -> dict[str, dict]:
    return {r["id"]: r for r in news_sync.load_news(str(tmp_path)).to_dicts()}


def test_next_tick_second_source_updates_stored_record(tmp_path):
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"))
    first = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(first) == 1 and first[0]["source_count"] == 1


    _tick(tmp_path, _row("em_1", "2026-06-26 10:03:00", EM_TITLE, "eastmoney"))

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1, f"跨批次重复多出了行: {[r['id'] for r in got]}"
    assert got[0]["id"] == "cls_1", "主记录仍是最早入库的那条"
    assert got[0]["source_count"] == 2, "已入库记录的 source_count 没被追加更新"
    assert set(got[0]["sources"].split(news_dedup.SOURCES_SEP)) == {"cls", "eastmoney"}


def test_cross_batch_outside_window_not_merged(tmp_path):
    far = news_dedup.MERGE_WINDOW_SECONDS + 600
    hh, mm = divmod(far // 60, 60)
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"))
    _tick(tmp_path, _row("em_1", f"2026-06-26 {10 + hh:02d}:{mm:02d}:00",
                         EM_TITLE, "eastmoney"))

    by_id = _rows_by_id(tmp_path)
    assert set(by_id) == {"cls_1", "em_1"}, "超窗口仍被合并 = 跨批次路径漏了窗口检查"
    assert by_id["cls_1"]["source_count"] == 1 and by_id["cls_1"]["sources"] == "cls"
    assert by_id["em_1"]["source_count"] == 1


def test_three_sources_across_three_ticks_accumulate(tmp_path):
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"))
    _tick(tmp_path, _row("em_1", "2026-06-26 10:03:00", EM_TITLE, "eastmoney"))
    _tick(tmp_path, _row("sina_1", "2026-06-26 10:06:00", SINA_TITLE, "sina"))

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1, f"三轮到达没塌成一条: {[r['id'] for r in got]}"
    assert got[0]["source_count"] == 3, "第三轮把第二轮的追加覆盖掉了(应取并集)"
    assert set(got[0]["sources"].split(news_dedup.SOURCES_SEP)) == \
        {"cls", "eastmoney", "sina"}


def test_accumulates_when_base_lives_in_archive(tmp_path):
    'compaction 之后基准行在 archive、修正记录在 delta 的那条路径也必须累加'
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"))
    news_sync.compact_news(str(tmp_path))
    _tick(tmp_path, _row("em_1", "2026-06-26 10:03:00", EM_TITLE, "eastmoney"))

    delta = pl.read_parquet(tmp_path / "news" / "news_delta.parquet").to_dicts()
    assert len(delta) == 1 and delta[0]["id"] == "cls_1", "应只写一条修正记录"
    assert not delta[0]["title"], "修正记录只带 sources/source_count, 不许携带其它字段"

    _tick(tmp_path, _row("sina_1", "2026-06-26 10:06:00", SINA_TITLE, "sina"))
    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1 and got[0]["source_count"] == 3
    assert set(got[0]["sources"].split(news_dedup.SOURCES_SEP)) == \
        {"cls", "eastmoney", "sina"}


def test_only_sources_columns_are_mutable(tmp_path):
    '多轮修正记录写进来后, title/content/time/source 一个字节都不许变'
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls", "原始正文"))
    news_sync.compact_news(str(tmp_path))
    _tick(tmp_path, _row("em_1", "2026-06-26 10:03:00", EM_TITLE, "eastmoney", "东财正文"))
    _tick(tmp_path, _row("sina_1", "2026-06-26 10:06:00", SINA_TITLE, "sina", "新浪正文"))

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1
    row = got[0]
    assert row["title"] == CLS_TITLE, "老记录的 title 被改写了 = 越过了两列的窄口径"
    assert row["content"] == "原始正文", "老记录的 content 被改写了"
    assert row["time"] == "2026-06-26 10:00:00", "老记录的 time 被改写了"
    assert row["source"] == "cls", "老记录的原始 source 被改写了"
    assert row["source_count"] == 3


    news_sync.compact_news(str(tmp_path))
    again = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(again) == 1
    assert again[0]["title"] == CLS_TITLE and again[0]["content"] == "原始正文"
    assert again[0]["source_count"] == 3


def test_field_level_merge_keeps_first_row_fields(tmp_path):
    """存储层直测: 同 id 两行字段全不同 → 只有 sources/source_count 取并集。"""
    df = pl.DataFrame([
        {"id": "x", "time": "2026-06-26 10:00:00", "title": "最初的标题",
         "content": "最初的正文", "source": "cls", "sources": "cls", "source_count": 1},
        {"id": "x", "time": "2026-06-26 11:00:00", "title": "后来的标题",
         "content": "后来的正文", "source": "sina", "sources": "sina", "source_count": 1},
    ])
    out = news_dedup.merge_stored_rows(df).to_dicts()
    assert len(out) == 1
    assert out[0]["title"] == "最初的标题" and out[0]["content"] == "最初的正文"
    assert out[0]["time"] == "2026-06-26 10:00:00" and out[0]["source"] == "cls"
    assert set(out[0]["sources"].split(news_dedup.SOURCES_SEP)) == {"cls", "sina"}
    assert out[0]["source_count"] == 2


def test_unrelated_news_across_ticks_not_merged(tmp_path):
    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00",
                         "财联社6月26日电，WTI原油期货收涨2.2%，报70.75美元/桶。", "cls"))
    _tick(tmp_path, _row("em_1", "2026-06-26 10:03:00",
                         "成都出台食品药品安全全民举报奖励办法 最高奖励100万元", "eastmoney"))

    by_id = _rows_by_id(tmp_path)
    assert set(by_id) == {"cls_1", "em_1"}, "不相关新闻跨批次被合并 = 阈值在新路径上失效"
    assert all(r["source_count"] == 1 for r in by_id.values())


def test_same_source_running_update_across_ticks_not_merged(tmp_path):
    """同源滚动更新(30亿→50亿, 相似度 0.94)跨批次也各留一行 —— 跨源判据仍在。"""
    _tick(tmp_path, _row("cls_1", "2026-06-18 10:00:00",
                         "财联社6月18日电，截至目前，南向资金净卖出额达30亿港元。", "cls"))
    _tick(tmp_path, _row("cls_2", "2026-06-18 10:04:00",
                         "财联社6月18日电，截至目前，南向资金净卖出额达50亿港元。", "cls"))

    by_id = _rows_by_id(tmp_path)
    assert set(by_id) == {"cls_1", "cls_2"}, "同源滚动更新被跨批次合并 = 丢掉资金流变化"
    assert all(r["source_count"] == 1 for r in by_id.values())


def test_refetched_row_does_not_duplicate_or_inflate(tmp_path):

    row = _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls")
    _tick(tmp_path, row)
    _tick(tmp_path, dict(row))
    _tick(tmp_path, dict(row))

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1 and got[0]["source_count"] == 1 and got[0]["sources"] == "cls"


def test_in_batch_merged_primary_patches_stored_record(tmp_path):

    _tick(tmp_path, _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"))
    merged = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("em_1", "2026-06-26 10:03:00", EM_TITLE, "eastmoney"),
    ])
    assert len(merged) == 1
    news_sync.sync_news(str(tmp_path), rows=merged)

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1 and got[0]["id"] == "cls_1"
    assert got[0]["source_count"] == 2
    assert got[0]["title"] == CLS_TITLE


def test_orphan_patch_never_leaks_as_empty_row(tmp_path):
    """基准行没了(archive 丢失/损坏)时, 孤儿修正记录必须被丢掉, 不许当成一条
    没标题没时间的新闻漏到读出口。"""
    (tmp_path / "news").mkdir(parents=True)
    pl.DataFrame([{"id": "cls_1", "sources": "cls,eastmoney", "source_count": 2,
                   "time": None, "title": None, "content": None, "source": None}]
                 ).write_parquet(tmp_path / "news" / "news_delta.parquet")

    assert news_sync.load_news(str(tmp_path)).height == 0


def test_history_cutoff_follows_merge_window():
    """回看窗口由 MERGE_WINDOW_SECONDS 决定, 不许在这条新路径上另起一个数。"""
    cut = news_dedup.history_cutoff([{"time": "2026-06-26 10:00:00"},
                                     {"time": "2026-06-26 10:20:00"}])
    assert cut == "2026-06-26 09:30:00"
    assert news_dedup.history_cutoff([{"time": "无法解析"}]) is None
