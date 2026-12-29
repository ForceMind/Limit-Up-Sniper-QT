from __future__ import annotations

import ast
from pathlib import Path

import polars as pl
import pytest

from app.services import news_ai

APP = Path(__file__).resolve().parents[1] / "app"


def _news(data_dir, n=5):
    nd = Path(data_dir) / "news"
    nd.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "id": [f"n{i}" for i in range(n)],
        "title": [f"标题{i}" for i in range(n)],
        "content": [f"正文{i}" for i in range(n)],
        "time": ["2026-08-17 10:00:00"] * n,
    }).write_parquet(nd / "news.parquet")
    return nd


def _fake_ai(monkeypatch, seen: list):
    """记录每次被送进 AI 的 news_id, 不真的调用网络。"""
    async def _batch(news):
        seen.append([str(r.get("id")) for r in news])
        return [{"news_id": str(r["id"]), "title": str(r.get("title", "")),
                 "codes": [], "names": [], "concept": "", "sentiment": "中性",
                 "time_scope": "短期", "category": "其他", "score": 1.0,
                 "reason": "测试"} for r in news]
    monkeypatch.setattr(news_ai, "analyze_news_batch", _batch)
    monkeypatch.setattr(news_ai, "ai_configured", lambda: True)


def test_second_round_does_not_resend_analyzed_news(tmp_path, monkeypatch):
    """核心回归: 第一轮分析完(结果只在 delta), 第二轮必须一条都不再送 AI。"""
    _news(tmp_path, 5)
    seen: list = []
    _fake_ai(monkeypatch, seen)

    pending1, added1 = news_ai.run_backlog_analysis(tmp_path, max_batches=5)
    assert (pending1, added1) == (5, 5)
    assert sum(len(b) for b in seen) == 5


    archive, delta = news_ai._ai_paths(tmp_path)
    assert delta.exists() and not archive.exists(), "前提变了, 本用例失去意义"

    seen.clear()
    pending2, added2 = news_ai.run_backlog_analysis(tmp_path, max_batches=5)
    assert pending2 == 0, f"第二轮仍认为有 {pending2} 条未分析 = 会重复烧钱"
    assert seen == [], f"第二轮又把这些送进了 AI: {seen}"
    assert added2 == 0


def test_partial_analysis_only_resends_the_rest(tmp_path, monkeypatch):
    """只分析了一部分时, 第二轮**只**补剩下的(既不重复也不漏)。"""
    _news(tmp_path, 10)
    seen: list = []
    _fake_ai(monkeypatch, seen)
    monkeypatch.setattr(news_ai, "_CHUNK", 15, raising=False)

    news_ai.run_backlog_analysis(tmp_path, max_batches=1, batch_size=4)
    first = {i for b in seen for i in b}
    assert len(first) == 4

    seen.clear()
    _pending, added = news_ai.run_backlog_analysis(tmp_path, max_batches=5)
    second = {i for b in seen for i in b}
    assert first & second == set(), f"重复送了: {first & second}"
    assert first | second == {f"n{i}" for i in range(10)}, "有新闻漏掉没分析"
    assert added == 6


def test_archive_only_is_also_respected(tmp_path, monkeypatch):
    """结果在 archive(已 compaction)时同样不重复 —— 修复不能只顾 delta 顾此失彼。"""
    nd = _news(tmp_path, 3)
    pl.DataFrame({"news_id": ["n0", "n1", "n2"]}).write_parquet(nd / "news_ai.parquet")
    seen: list = []
    _fake_ai(monkeypatch, seen)

    pending, added = news_ai.run_backlog_analysis(tmp_path, max_batches=5)
    assert (pending, added) == (0, 0) and seen == []


def test_no_call_site_builds_its_own_analyzed_set():
    '禁止任何地方再从 news_ai.parquet 自己拼"已分析"集合'
    offenders = []
    for py in APP.rglob("*.py"):
        src = py.read_text(encoding="utf-8")
        if "news_id" not in src:
            continue
        tree = ast.parse(src)
        for node in ast.walk(tree):

            if not isinstance(node, ast.Subscript):
                continue
            if not (isinstance(node.slice, ast.Constant) and node.slice.value == "news_id"):
                continue
            call = node.value
            if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in (
                    "read_parquet", "scan_parquet"):

                fn = next((f for f in ast.walk(tree)
                           if isinstance(f, ast.FunctionDef)
                           and f.lineno <= node.lineno <= (f.end_lineno or f.lineno)), None)
                if py.name == "news_ai.py" and fn and fn.name == "analyzed_ids":
                    continue
                offenders.append(f"{py.relative_to(APP)}:{node.lineno}")
    assert not offenders, (
        "这些地方在自己拼已分析集合(会漏掉 delta, 2026-08-17 烧钱 bug 同款), "
        f"请改走 news_ai.analyzed_ids: {offenders}")


@pytest.mark.parametrize("fn_name", ["run_backlog_analysis"])
def test_backlog_uses_analyzed_ids_by_name(fn_name):
    """更直接的一条: 补跑函数体内必须出现 analyzed_ids 调用(防有人改回去)。"""
    src = (APP / "services" / "news_ai.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(f for f in ast.walk(tree)
              if isinstance(f, ast.FunctionDef) and f.name == fn_name)
    calls = {getattr(n.func, "id", "") or getattr(n.func, "attr", "")
             for n in ast.walk(fn) if isinstance(n, ast.Call)}
    assert "analyzed_ids" in calls, f"{fn_name} 必须用 analyzed_ids 取已分析集合"
