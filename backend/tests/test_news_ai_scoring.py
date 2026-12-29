'新闻AI游资提示词移植回归: score/concept 字段解析+存储(向后兼容)'
from __future__ import annotations

import polars as pl

from app.services import news_ai


def test_safe_score_bounds():
    assert news_ai._safe_score("8.5") == 8.5
    assert news_ai._safe_score(15) == 10.0
    assert news_ai._safe_score(-3) == 0.0
    assert news_ai._safe_score(None) == 0.0
    assert news_ai._safe_score("垃圾") == 0.0


def test_safe_score_rejects_non_finite():
    '⚠️ 非有限值必须落 0, 不能变成**满分**'
    assert news_ai._safe_score("NaN") == 0.0
    assert news_ai._safe_score(float("nan")) == 0.0
    assert news_ai._safe_score(float("inf")) == 0.0
    assert news_ai._safe_score("Infinity") == 0.0
    assert news_ai._safe_score("-Inf") == 0.0
    assert news_ai._safe_score("abc") == 0.0
    assert news_ai._safe_score(8.5) == 8.5


def test_persist_never_stores_non_finite_score(tmp_path):
    """存储边界也要挡: 手工构造的记录绕过 _analyze_chunk 也不能把 nan 写进 parquet。"""
    recs = [{"news_id": "n_nan", "title": "t", "codes": [], "names": [],
             "concept": "", "sentiment": "中性", "category": "其他",
             "score": float("nan"), "reason": "r"}]
    news_ai.persist_analysis(str(tmp_path), recs)
    df = news_ai.load_analysis(tmp_path)
    assert df["score"][0] == 0.0


def test_extract_json_with_score_concept():
    txt = ('[{"idx":0,"codes":["600519"],"names":["贵州茅台"],"concept":"白酒",'
           '"sentiment":"利好","category":"公司公告","score":8.5,"reason":"重磅"}]')
    j = news_ai._extract_json(txt)
    assert j[0]["concept"] == "白酒"
    assert j[0]["score"] == 8.5


def test_persist_includes_score_concept(tmp_path):
    recs = [{
        "news_id": "n1", "title": "t", "codes": ["600519"], "names": ["茅台"],
        "concept": "白酒", "sentiment": "利好", "category": "公司公告",
        "score": 8.5, "reason": "r",
    }]
    n = news_ai.persist_analysis(str(tmp_path), recs)
    assert n == 1
    df = news_ai.load_analysis(tmp_path)
    assert "concept" in df.columns and "score" in df.columns
    assert df["score"][0] == 8.5
    assert df["concept"][0] == "白酒"


def test_internal_chunking_splits_large_batch(monkeypatch):
    """内部分块: 无论传入多少条, 按 _CHUNK 拆分逐块调用(防大批量输出截断)。"""
    import asyncio
    calls = []

    async def fake_chunk(chunk, *_a, **_k):
        calls.append(len(chunk))
        return [{"news_id": n["id"]} for n in chunk]

    monkeypatch.setattr(news_ai, "_analyze_chunk", fake_chunk)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)
    news = [{"id": str(i), "title": "t"} for i in range(37)]
    r = asyncio.run(news_ai.analyze_news_batch(news))
    assert sorted(calls) == [7, 15, 15]
    assert len(r) == 37


def test_persist_backward_compat_old_rows(tmp_path):
    """旧 parquet(无 score/concept)与新记录合并: diagonal_relaxed 填 null, 不崩。"""
    out = tmp_path / "news" / "news_ai.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)

    pl.DataFrame([{"news_id": "old1", "title": "o", "codes": "", "names": "",
                   "sentiment": "中性", "category": "其他", "reason": ""}]).write_parquet(out)
    recs = [{"news_id": "new1", "title": "t", "codes": [], "names": [],
             "concept": "芯片", "sentiment": "利好", "category": "行业动态",
             "score": 7.0, "reason": "r"}]
    news_ai.persist_analysis(str(tmp_path), recs)
    df = news_ai.load_analysis(tmp_path)
    assert set(df["news_id"].to_list()) == {"old1", "new1"}
    assert "score" in df.columns
