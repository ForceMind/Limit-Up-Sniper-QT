'新闻多源去重合并(需求⑫)回归'
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import polars as pl

from app.services import news_ai, news_dedup, news_sync


CLS_TITLE = "财联社6月26日电，韩国总统李在明表示，到2030年培育5家市值达1万亿韩元的国防创新企业。"
EM_TITLE = "韩国总统李在明：到2030年培育5家市值达1万亿韩元的国防创新企业"


def _row(nid, t, title, source, content=""):
    return {"id": nid, "time": t, "title": title, "content": content, "source": source}


def test_cross_source_same_event_merges():
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("em_1", "2026-06-26 10:01:30", EM_TITLE, "eastmoney"),
    ])
    assert len(out) == 1, f"同事件未合并: {[o['title'] for o in out]}"
    main = out[0]
    assert main["id"] == "cls_1", "主记录应是**最早到达**的那条"
    assert main["title"] == CLS_TITLE, "主记录的原始字段不许被改写"
    assert main["source"] == "cls", "原始 source 字段保持不动"
    assert main["source_count"] == 2
    assert set(main["sources"].split(news_dedup.SOURCES_SEP)) == {"cls", "eastmoney"}


def test_three_sources_collapse_to_one():
    """三家转发 → 一条, source_count=3(共振强度不再被拆行虚高)。"""
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("em_1", "2026-06-26 10:01:30", EM_TITLE, "eastmoney"),
        _row("sina_1", "2026-06-26 10:02:10",
             "韩国总统李在明:到2030年培育5家市值达1万亿韩元的国防创新企业", "sina"),
    ])
    assert len(out) == 1 and out[0]["source_count"] == 3
    assert set(out[0]["sources"].split(",")) == {"cls", "eastmoney", "sina"}


def test_similar_titles_outside_time_window_not_merged():
    far = news_dedup.MERGE_WINDOW_SECONDS + 600
    hh, mm = divmod(far // 60, 60)
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("em_1", f"2026-06-26 {10 + hh:02d}:{mm:02d}:00", EM_TITLE, "eastmoney"),
    ])
    assert len(out) == 2, "超出时间窗口仍被合并 = 窗口限制没生效"
    assert all(o["source_count"] == 1 for o in out)
    assert [o["sources"] for o in out] == ["cls", "eastmoney"]


def test_boundary_inside_window_still_merges():
    """窗口内沿(窗口-60s)仍合并 —— 防止上面那条用例靠"永远不合并"蒙混过关。"""
    near = news_dedup.MERGE_WINDOW_SECONDS - 60
    hh, mm = divmod(near // 60, 60)
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("em_1", f"2026-06-26 {10 + hh:02d}:{mm:02d}:00", EM_TITLE, "eastmoney"),
    ])
    assert len(out) == 1 and out[0]["source_count"] == 2


def test_unrelated_titles_same_time_not_merged():
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00",
             "财联社6月26日电，WTI原油期货收涨2.2%，报70.75美元/桶。", "cls"),
        _row("em_1", "2026-06-26 10:00:20",
             "成都出台食品药品安全全民举报奖励办法 最高奖励100万元", "eastmoney"),
    ])
    assert len(out) == 2, "不相关新闻被合并 = 相似度阈值太松"
    assert all(o["source_count"] == 1 for o in out)


def test_near_miss_titles_not_merged():

    out = news_dedup.merge_same_event([
        _row("em_1", "2026-06-26 10:00:00",
             "杰富瑞将应用材料公司目标价从510美元上调至770美元", "eastmoney"),
        _row("cls_1", "2026-06-26 10:05:27",
             "财联社6月26日电，杰富瑞将莫德纳目标价从45美元上调至53美元。", "cls"),
    ])
    assert len(out) == 2, "0.65 档近似标题被合并 = 阈值掉到噪声里了"


def test_same_source_running_update_not_merged():
    """同源"滚动更新"(30亿→50亿)相似度 0.94, 但必须各留一行 —— 跨源才算重复报道。"""
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-18 10:00:00",
             "财联社6月18日电，截至目前，南向资金净卖出额达30亿港元。", "cls"),
        _row("cls_2", "2026-06-18 10:04:00",
             "财联社6月18日电，截至目前，南向资金净卖出额达50亿港元。", "cls"),
    ])
    assert len(out) == 2, "同源滚动更新被合并 = 丢掉了资金流的变化过程"


def test_merge_constants_pinned():
    '窗口/阈值是在 1660 条真实快讯上扫出来的(依据见 news_dedup 常量注释)'
    assert news_dedup.MERGE_WINDOW_SECONDS == 1800
    assert news_dedup.MERGE_SIMILARITY_THRESHOLD == 0.75


def test_normalize_strips_dateline_and_column_tag():
    assert news_dedup.normalize_title("财联社6月30日电，WTI原油期货收涨2.2%") == \
        news_dedup.normalize_title("WTI原油期货收涨2.2%")
    assert news_dedup.normalize_title("【电报解读】国内首个第四代半导体项目落户郑州") == \
        news_dedup.normalize_title("国内首个第四代半导体项目落户郑州")

    assert news_dedup.normalize_title("日经225指数历史首次突破70,000点。") == \
        news_dedup.normalize_title("日经２２５指数历史首次突破70000点")


def test_normalize_keeps_long_bracket_title():
    """长括号内容是标题本身, 剥掉会丢信息 —— 只剥 ≤8 字的栏目标签。"""
    norm = news_dedup.normalize_title("【美国查封近400个盗播世界杯赛事域名】美国司法部官员说")
    assert "美国查封近400个盗播世界杯赛事域名" in norm


def test_unparseable_time_never_merges():
    """时间解析不了 → fail-closed, 不参与合并(无窗口可判, 宁可留两行)。"""
    out = news_dedup.merge_same_event([
        _row("cls_1", "", CLS_TITLE, "cls"),
        _row("em_1", "", EM_TITLE, "eastmoney"),
    ])
    assert len(out) == 2 and all(o["source_count"] == 1 for o in out)


def test_exact_id_dedup_still_applies():
    """合并接管了原 `unique(["id"])` 的职责 —— 同 id 仍只留第一条。"""
    out = news_dedup.merge_same_event([
        _row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls"),
        _row("cls_1", "2026-06-26 10:00:00", "重复投递的同一条", "cls"),
    ])
    assert len(out) == 1 and out[0]["title"] == CLS_TITLE


def test_legacy_parquet_without_new_columns_reads_fine(tmp_path):
    (tmp_path / "news").mkdir(parents=True)
    pl.DataFrame([
        {"id": "old1", "time": "2026-05-01 09:00:00", "title": "旧闻",
         "content": "", "source": "eastmoney"},
    ]).write_parquet(tmp_path / "news" / "news.parquet")

    got = news_sync.load_news(str(tmp_path))
    assert got.height == 1
    row = got.to_dicts()[0]
    assert row["source_count"] == 1, "旧数据缺省 source_count 必须是 1"
    assert row["sources"] == "eastmoney", "旧数据 sources 缺省=自己的 source"


def test_legacy_archive_concats_with_new_delta(tmp_path):
    """老 archive(5列) + 新 delta(7列) 混读不报错, 两边字段都在。"""
    (tmp_path / "news").mkdir(parents=True)
    pl.DataFrame([{"id": "old1", "time": "2026-05-01 09:00:00", "title": "旧闻",
                   "content": "", "source": "eastmoney"}]
                 ).write_parquet(tmp_path / "news" / "news.parquet")
    news_sync.sync_news(str(tmp_path), rows=[
        _row("cls_9", "2026-06-26 10:00:00", CLS_TITLE, "cls")])

    got = news_sync.load_news(str(tmp_path))
    assert got.height == 2
    by_id = {r["id"]: r for r in got.to_dicts()}
    assert by_id["old1"]["source_count"] == 1 and by_id["old1"]["sources"] == "eastmoney"
    assert by_id["cls_9"]["source_count"] == 1


    news_sync.compact_news(str(tmp_path))
    again = news_sync.load_news(str(tmp_path))
    assert again.height == 2
    assert set(again.columns) >= {"id", "time", "title", "content", "source",
                                  "sources", "source_count"}


def test_ensure_merge_columns_repairs_null_values():
    """列在但值是 null/空串(diagonal concat 的产物) → 也要补回缺省, 不许漏出 null。"""
    df = pl.DataFrame({"id": ["a"], "source": ["cls"],
                       "sources": [None], "source_count": [None]})
    out = news_dedup.ensure_merge_columns(df).to_dicts()[0]
    assert out["sources"] == "cls" and out["source_count"] == 1


def test_fetch_all_sources_merges_across_fetchers(monkeypatch):
    monkeypatch.setattr(news_sync, "fetch_recent_news",
                        lambda pages=2: pl.DataFrame([
                            _row("em_1", "2026-06-26 10:01:30", EM_TITLE, "eastmoney")]))
    monkeypatch.setattr(news_sync, "_fetch_cls",
                        lambda: [_row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls")])
    monkeypatch.setattr(news_sync, "_fetch_sina", lambda: [])

    df = news_sync.fetch_all_sources(pages=1)
    assert df.height == 1, "入库入口没做同事件合并"
    row = df.to_dicts()[0]
    assert row["id"] == "cls_1" and row["source_count"] == 2
    assert set(row["sources"].split(",")) == {"cls", "eastmoney"}


def test_sync_persists_merge_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(news_sync, "fetch_recent_news",
                        lambda pages=2: pl.DataFrame([
                            _row("em_1", "2026-06-26 10:01:30", EM_TITLE, "eastmoney")]))
    monkeypatch.setattr(news_sync, "_fetch_cls",
                        lambda: [_row("cls_1", "2026-06-26 10:00:00", CLS_TITLE, "cls")])
    monkeypatch.setattr(news_sync, "_fetch_sina", lambda: [])
    news_sync.sync_news(str(tmp_path))

    got = news_sync.load_news(str(tmp_path)).to_dicts()
    assert len(got) == 1 and got[0]["source_count"] == 2


def _capture_prompt(monkeypatch) -> dict:
    seen: dict = {}

    async def _fake(messages, **kwargs):
        seen["user"] = messages[-1]["content"]
        return '[{"idx": 0}]'

    monkeypatch.setattr(news_ai, "generate_ai_text", _fake)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    return seen


def test_single_source_prompt_line_unchanged(monkeypatch):
    """回归: source_count=1(以及字段根本不存在时)提示词与合并前**逐字相同**。"""
    seen = _capture_prompt(monkeypatch)
    asyncio.run(news_ai.analyze_news_batch([
        {"id": "n1", "title": "某公司发布定增预案"},
        {"id": "n2", "title": "某公司中标大单", "source_count": 1},
    ]))
    assert seen["user"] == "以下是快讯列表:\n0. 某公司发布定增预案\n1. 某公司中标大单"


def test_multi_source_prompt_carries_hint(monkeypatch):
    seen = _capture_prompt(monkeypatch)
    asyncio.run(news_ai.analyze_news_batch([
        {"id": "n1", "title": "某公司中标大单", "source_count": 3,
         "sources": "cls,eastmoney,sina"},
    ]))
    assert seen["user"] == "以下是快讯列表:\n0. [3家媒体报道] 某公司中标大单"


def test_bad_source_count_falls_back_to_no_hint(monkeypatch):
    """脏值(None/非数字)不许把提示词搞崩 —— 静默退回单源写法。"""
    seen = _capture_prompt(monkeypatch)
    asyncio.run(news_ai.analyze_news_batch([
        {"id": "n1", "title": "标题A", "source_count": None},
        {"id": "n2", "title": "标题B", "source_count": "乱填"},
    ]))
    assert seen["user"] == "以下是快讯列表:\n0. 标题A\n1. 标题B"


def _fake_request(tmp_path):
    """仿 FastAPI Request: 两个接口都只取 request.app.state.repo.store.data_dir。"""
    ns = SimpleNamespace
    return ns(app=ns(state=ns(repo=ns(store=ns(data_dir=str(tmp_path))))))


def test_list_news_exposes_merge_fields(tmp_path):
    from app.api import news as news_api

    news_sync.sync_news(str(tmp_path), rows=[
        {"id": "cls_1", "time": "2026-06-26 10:00:00", "title": CLS_TITLE,
         "content": "", "source": "cls", "sources": "cls,eastmoney", "source_count": 2},
    ])

    out = news_api.list_news(_fake_request(tmp_path),  # type: ignore[arg-type]
                             limit=50, offset=0, search="", sentiment="",
                             source="", category="", analyzed="")
    item = out["items"][0]
    assert item["source_count"] == 2
    assert item["sources"] == ["cls", "eastmoney"], "源 key 原样透传(与本接口 source 口径一致)"


def test_quant_news_payload_exposes_merge_fields(tmp_path):
    from app.api.user_bff import common as bff

    news_sync.sync_news(str(tmp_path), rows=[
        {"id": "cls_1", "time": "2026-06-26 10:00:00", "title": CLS_TITLE,
         "content": "", "source": "cls", "sources": "cls,eastmoney", "source_count": 2},
    ])
    payload = bff._news_payload(_fake_request(tmp_path))   # type: ignore[arg-type]
    item = payload["items"][0]
    assert item["source_count"] == 2
    assert item["sources"] == ["财联社", "东方财富"], "本接口 source 走中文映射, sources 应一致"
