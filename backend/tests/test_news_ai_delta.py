import json
import threading

import polars as pl
import pytest

from app.services import news_ai


def _rec(i: int, sentiment: str = "利好") -> dict:
    return {"news_id": f"n{i}", "title": f"标题{i}", "codes": ["600000"],
            "names": ["浦发银行"], "concept": "银行", "sentiment": sentiment,
            "category": "行业动态", "score": 5.0, "reason": "测试"}


def test_persist_writes_delta_not_archive(tmp_path):
    """平时只碰 delta —— archive 不该被每次分析重写(这就是 -40x 的来源)。"""
    news_ai.persist_analysis(str(tmp_path), [_rec(1)])
    archive, delta = news_ai._ai_paths(tmp_path)
    assert delta.exists()
    assert not archive.exists()
    assert news_ai.load_analysis(tmp_path).height == 1


def test_persist_returns_written_count_not_table_height(tmp_path):
    """返回值是"这次写了几条", 不是整张表的行数(旧实现让调用方报出 21 万)。"""
    assert news_ai.persist_analysis(str(tmp_path), [_rec(i) for i in range(3)]) == 3
    assert news_ai.persist_analysis(str(tmp_path), [_rec(9)]) == 1
    assert news_ai.load_analysis(tmp_path).height == 4


def test_load_analysis_merges_and_delta_wins(tmp_path):
    """同 news_id 以 delta(更新)为准。"""
    archive, delta = news_ai._ai_paths(tmp_path)
    archive.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([{"news_id": "n1", "title": "旧", "codes": "", "names": "",
                   "concept": "", "sentiment": "中性", "category": "其他",
                   "score": 1.0, "reason": "旧"}]).write_parquet(archive)
    news_ai.persist_analysis(str(tmp_path), [_rec(1, sentiment="利好")])

    df = news_ai.load_analysis(tmp_path)
    assert df.height == 1
    assert df["sentiment"][0] == "利好"


def test_compaction_merges_and_removes_delta(tmp_path):
    news_ai.persist_analysis(str(tmp_path), [_rec(i) for i in range(5)])
    archive, delta = news_ai._ai_paths(tmp_path)
    assert news_ai.compact_analysis(tmp_path) == 5
    assert archive.exists() and not delta.exists()
    assert news_ai.load_analysis(tmp_path).height == 5


def test_compaction_triggers_at_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(news_ai, "_DELTA_COMPACT_ROWS", 10)
    news_ai.persist_analysis(str(tmp_path), [_rec(i) for i in range(9)])
    archive, delta = news_ai._ai_paths(tmp_path)
    assert delta.exists() and not archive.exists()

    news_ai.persist_analysis(str(tmp_path), [_rec(100), _rec(101)])
    assert archive.exists() and not delta.exists()
    assert news_ai.load_analysis(tmp_path).height == 11


def test_analyzed_ids_covers_both_files(tmp_path):
    """已分析集合必须覆盖 archive+delta —— 只看一边会把已分析的新闻再分析一遍(烧钱)。"""
    news_ai.persist_analysis(str(tmp_path), [_rec(1), _rec(2)])
    news_ai.compact_analysis(tmp_path)
    news_ai.persist_analysis(str(tmp_path), [_rec(3)])
    assert news_ai.analyzed_ids(tmp_path) == {"n1", "n2", "n3"}


def test_concurrent_persist_and_compact_lose_nothing(tmp_path):
    """persist 与 compact 并发不得丢条目(news_sync 评审 R6 #2 的同款陷阱)。"""
    errs: list[Exception] = []

    def w_persist(base: int):
        try:
            for k in range(5):
                news_ai.persist_analysis(str(tmp_path), [_rec(base * 5 + k)])
        except Exception as e:
            errs.append(e)

    def w_compact():
        try:
            for _ in range(5):
                news_ai.compact_analysis(tmp_path)
        except Exception as e:
            errs.append(e)

    ts = [threading.Thread(target=w_persist, args=(i,)) for i in range(8)]
    ts += [threading.Thread(target=w_compact) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert not errs, f"并发抛异常: {errs[:3]}"
    got = set(news_ai.load_analysis(tmp_path)["news_id"].to_list())
    missing = {f"n{i}" for i in range(40)} - got
    assert not missing, f"丢失 {len(missing)} 条: {sorted(missing)[:8]}"


def test_corrupt_delta_self_heals(tmp_path):
    news_ai.persist_analysis(str(tmp_path), [_rec(1)])
    _, delta = news_ai._ai_paths(tmp_path)
    delta.write_bytes(b"not a parquet")
    assert news_ai.load_analysis(tmp_path).is_empty()
    assert delta.with_suffix(".parquet.corrupt").exists()
    news_ai.persist_analysis(str(tmp_path), [_rec(2)])
    assert news_ai.load_analysis(tmp_path).height == 1


def test_no_tmp_leftover(tmp_path):
    news_ai.persist_analysis(str(tmp_path), [_rec(1)])
    assert not list((tmp_path / "news").glob("*.tmp"))


def test_ratchet_no_direct_archive_reads_outside_news_ai():
    '除 news_ai.py 自身外, 谁都不许直接读 news_ai.parquet'
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    allow = {
        "services/news_ai.py",


        "api/remote/tasks/data.py",
        "main.py",
    }
    offenders = []
    for p in root.rglob("*.py"):
        rel = p.relative_to(root).as_posix()
        if rel in allow:
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for i, ln in enumerate(txt.splitlines(), 1):

            if '"news_ai.parquet"' in ln and not ln.lstrip().startswith("#"):
                offenders.append(f"{rel}:{i}")
    assert not offenders, ("这些地方仍在直接碰 news_ai.parquet, 会读不到 delta: "
                           + ", ".join(offenders))


def test_ratchet_persist_never_rewrites_archive():
    """persist_analysis 只能写 delta —— 写 archive 就退回 O(n) 全表重写了。"""
    import inspect
    src = inspect.getsource(news_ai.persist_analysis)
    assert "_atomic_write(df, delta)" in src

    assert "_atomic_write(df, archive)" not in src
    assert "_safe_read(archive)" not in src
    assert "read_parquet(archive)" not in src


def test_mutation_reading_archive_only_misses_delta(tmp_path):
    """变异: 读只看 archive → 新分析读不到(静默陈旧), 正是棘轮要防的失真。"""
    news_ai.persist_analysis(str(tmp_path), [_rec(1)])
    news_ai.compact_analysis(tmp_path)
    news_ai.persist_analysis(str(tmp_path), [_rec(2)])

    archive, _ = news_ai._ai_paths(tmp_path)
    only_archive = pl.read_parquet(archive)
    assert only_archive.height == 1
    assert news_ai.load_analysis(tmp_path).height == 2


def test_seed_and_import_paths_compact_before_rewrite():
    """批量写 archive 的两处必须先 compact(否则旧 delta 盖住新导入)。"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    for rel in ("main.py", "api/remote/tasks/data.py"):
        txt = (root / rel).read_text(encoding="utf-8")
        assert "compact_analysis" in txt, f"{rel} 直接改写 archive 却没先 compact"


def test_json_roundtrip_of_records_unchanged(tmp_path):
    """字段规范化(codes/names 逗号串、score 兜底)在增量化后不变。"""
    recs = [{"news_id": "n_nan", "title": "t", "codes": ["600519", "000001"],
             "names": ["茅台"], "concept": "白酒", "sentiment": "利好",
             "category": "公司公告", "score": float("nan"), "reason": "r"}]
    news_ai.persist_analysis(str(tmp_path), recs)
    df = news_ai.load_analysis(tmp_path)
    assert df["codes"][0] == "600519,000001"
    assert df["score"][0] == 0.0
    assert json.loads(json.dumps(df["concept"][0])) == "白酒"


@pytest.mark.parametrize("n", [0, 1])
def test_empty_records_is_noop(tmp_path, n):
    assert news_ai.persist_analysis(str(tmp_path), []) == 0
    assert news_ai.load_analysis(tmp_path).is_empty()
