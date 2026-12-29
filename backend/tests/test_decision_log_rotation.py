import json

from app.services import decision_log as dl


def _write(dd, recs):
    """直接落盘构造历史(绕开 log_decision 的实时 ts)。"""
    with (dd / "decision_log.jsonl").open("a", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _rec(i, day, mid="m1", dec="bought", dedup=None):
    r = {"id": f"id{i:04d}", "ts": f"{day}T10:0{i % 6}:00+08:00", "model_id": mid,
         "model_name": "模型甲", "model_kind": "gbdt", "code": "600000",
         "decision": dec, "reason": "测试"}
    if dedup:
        r["dedup_key"] = dedup
    return r


def _snapshot(dd):
    """滚存前后必须逐字相同的那组读结果。"""
    return {
        "page1": dl.read_decisions(dd, limit=5),
        "page2": dl.read_decisions(dd, limit=5, offset=5),
        "by_model": dl.read_decisions(dd, limit=50, model_id="m2"),
        "by_date": dl.read_decisions(dd, limit=50, date="2026-08-11"),
        "by_dec": dl.read_decisions(dd, limit=50, decision="rejected"),
        "models": dl.list_decision_models(dd),
        "dates": dl.list_decision_dates(dd),
        "dates_m2": dl.list_decision_dates(dd, "m2"),
        "stats": dl.daily_stats(dd),
    }


def _seed(dd):
    for n, day in enumerate(["2026-08-10", "2026-08-11", "2026-08-12"]):
        for i in range(6):
            mid = "m1" if i % 2 == 0 else "m2"
            dec = "bought" if i % 3 else "rejected"
            _write(dd, [_rec(n * 10 + i, day, mid, dec)])


def test_reads_identical_before_and_after_rotation(tmp_path, monkeypatch):
    _seed(tmp_path)
    before = _snapshot(tmp_path)


    d = tmp_path / "decision_log"
    d.mkdir()
    (tmp_path / "decision_log.jsonl").rename(d / "decisions-20260812-120000.jsonl")
    dl._AGG_CACHE.clear()

    assert _snapshot(tmp_path) == before


def test_rotation_only_at_day_boundary(tmp_path, monkeypatch):
    """同一天的记录绝不能被劈到两个文件(dedup_key 的正确性靠这条)。"""
    monkeypatch.setattr(dl, "_ROTATE_BYTES", 1)
    _write(tmp_path, [_rec(1, "2026-08-12")])


    dl._maybe_rotate(tmp_path, "2026-08-12")
    assert not (tmp_path / "decision_log").exists()


    dl._maybe_rotate(tmp_path, "2026-08-13")
    archives = list((tmp_path / "decision_log").glob("decisions-*.jsonl"))
    assert len(archives) == 1
    assert not (tmp_path / "decision_log.jsonl").exists()


def test_dedup_survives_rotation(tmp_path, monkeypatch):
    """同 dedup_key 只算最后一条 —— 滚存后仍然如此(因为同日不跨文件)。"""
    monkeypatch.setattr(dl, "_ROTATE_BYTES", 1)
    key = "m1:600000:2026-08-12"
    _write(tmp_path, [_rec(1, "2026-08-12", dec="rejected", dedup=key),
                      _rec(2, "2026-08-12", dec="bought", dedup=key)])
    dl._AGG_CACHE.clear()
    assert dl.read_decisions(tmp_path, limit=10)["total"] == 1

    dl._maybe_rotate(tmp_path, "2026-08-13")
    _write(tmp_path, [_rec(3, "2026-08-13")])
    dl._AGG_CACHE.clear()
    got = dl.read_decisions(tmp_path, limit=10)
    assert got["total"] == 2
    assert [r["decision"] for r in got["items"]] == ["bought", "bought"]


def test_pagination_stops_early_across_files(tmp_path, monkeypatch):
    """第一页只该读最新文件, 老归档一个都别翻(有界读取的核心)。"""
    d = tmp_path / "decision_log"
    d.mkdir()
    for n, day in enumerate(["2026-08-05", "2026-08-06", "2026-08-07"]):
        with (d / f"decisions-2026080{n + 5}-120000.jsonl").open("w", encoding="utf-8") as f:
            for i in range(20):
                f.write(json.dumps(_rec(n * 100 + i, day), ensure_ascii=False) + "\n")
    _write(tmp_path, [_rec(900 + i, "2026-08-08") for i in range(20)])
    dl._AGG_CACHE.clear()
    dl.read_decisions(tmp_path, limit=1)
    dl._AGG_CACHE.clear()

    opened: list[str] = []
    real_open = dl.Path.open

    def _spy(self, *a, **k):
        opened.append(self.name)
        return real_open(self, *a, **k)

    monkeypatch.setattr(dl.Path, "open", _spy)
    page = dl.read_decisions(tmp_path, limit=10)
    assert len(page["items"]) == 10
    assert page["total"] == 80

    assert {n for n in opened if n.endswith(".jsonl")} == {"decision_log.jsonl"}


def test_totals_come_from_cache_not_rescan(tmp_path, monkeypatch):
    """聚合缓存命中后不应重读文件(归档不变 → 每进程只算一次)。"""
    _seed(tmp_path)
    dl._AGG_CACHE.clear()
    dl.daily_stats(tmp_path)

    opened: list[str] = []
    real_open = dl.Path.open
    monkeypatch.setattr(dl.Path, "open",
                        lambda self, *a, **k: (opened.append(self.name),
                                               real_open(self, *a, **k))[1])
    dl.daily_stats(tmp_path)
    dl.list_decision_models(tmp_path)
    dl.list_decision_dates(tmp_path)
    assert opened == []


def test_stale_sidecar_is_rejected(tmp_path):
    '伴生聚合带源文件指纹: 源文件变了就作废重算, 绝不端出陈旧数字'
    d = tmp_path / "decision_log"
    d.mkdir()
    arch = d / "decisions-20260805-120000.jsonl"
    with arch.open("w", encoding="utf-8") as f:
        f.write(json.dumps(_rec(1, "2026-08-05"), ensure_ascii=False) + "\n")
    dl._AGG_CACHE.clear()
    assert dl._file_agg(arch, archived=True)["n"] == 1
    assert arch.with_suffix(".jsonl.agg.json").exists()


    with arch.open("a", encoding="utf-8") as f:
        f.write(json.dumps(_rec(2, "2026-08-05"), ensure_ascii=False) + "\n")
    dl._AGG_CACHE.clear()
    assert dl._file_agg(arch, archived=True)["n"] == 2


def test_get_decision_searches_newest_first(tmp_path):
    d = tmp_path / "decision_log"
    d.mkdir()
    with (d / "decisions-20260805-120000.jsonl").open("w", encoding="utf-8") as f:
        f.write(json.dumps(_rec(1, "2026-08-05"), ensure_ascii=False) + "\n")
    _write(tmp_path, [_rec(2, "2026-08-12")])
    dl._AGG_CACHE.clear()
    assert dl.get_decision(tmp_path, "id0002")["ts"].startswith("2026-08-12")
    assert dl.get_decision(tmp_path, "id0001")["ts"].startswith("2026-08-05")
    assert dl.get_decision(tmp_path, "nope") is None


def test_view_reports_truncation_honestly(tmp_path, monkeypatch):
    """扫不完就得说扫不完 —— 不能让 skip 计数看起来像全量统计。"""
    from app.services import model_runtime_view as mv

    d = tmp_path / "decision_log"
    d.mkdir()
    for n in range(3):
        with (d / f"decisions-2026080{n + 5}-120000.jsonl").open("w", encoding="utf-8") as f:
            f.write(json.dumps(_rec(n, f"2026-08-0{n + 5}"), ensure_ascii=False) + "\n")
    _write(tmp_path, [_rec(9, "2026-08-12")])

    monkeypatch.setattr(mv, "_DECISION_TAIL_BYTES", 10 ** 9)
    _, meta = mv._scan_decisions(tmp_path, {"m1"}, keep=5, detail=False)
    assert meta["files_scanned"] == 4 and meta["tail_truncated"] is False

    monkeypatch.setattr(mv, "_DECISION_TAIL_BYTES", 1)
    _, meta = mv._scan_decisions(tmp_path, {"m1"}, keep=5, detail=False)
    assert meta["files_scanned"] == 1
    assert meta["tail_truncated"] is True
    assert meta["files_total"] == 4


def test_mutation_rotate_midday_breaks_dedup(tmp_path, monkeypatch):
    """变异: 去掉"日切才滚存"这条 → 同日被劈开, 去重漏算, 总数变多。

    这条测试证明 `_maybe_rotate` 里那个 `last_day >= today` 判断不是装饰品。
    """
    key = "m1:600000:2026-08-12"
    _write(tmp_path, [_rec(1, "2026-08-12", dec="rejected", dedup=key)])


    d = tmp_path / "decision_log"
    d.mkdir()
    (tmp_path / "decision_log.jsonl").rename(d / "decisions-20260812-100000.jsonl")
    _write(tmp_path, [_rec(2, "2026-08-12", dec="bought", dedup=key)])
    dl._AGG_CACHE.clear()


    assert dl.read_decisions(tmp_path, limit=10)["total"] == 2
