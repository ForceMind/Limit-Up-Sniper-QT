from __future__ import annotations

from types import SimpleNamespace

import polars as pl

from app.api.user_bff import common as compat


def _req(tmp_path):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(tmp_path))))))


def _seed(tmp_path, rows):
    nd = tmp_path / "news"
    nd.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(nd / "news.parquet")


def test_as_of_filters_to_cutoff(tmp_path, monkeypatch):
    _seed(tmp_path, [
        {"id": "old", "time": "2026-07-10 09:00:00", "title": "旧闻", "content": "", "source": "em"},
        {"id": "new", "time": "2026-07-20 09:00:00", "title": "新闻", "content": "", "source": "em"},
    ])
    r = compat._news_payload(_req(tmp_path), as_of="2026-07-10")
    ids = {i["id"] for i in r["items"]}
    assert ids == {"old"}, "选历史日 07-10 不应看到 07-20 的未来新闻"
    assert r["has_requested_date_data"] is True
    assert r["data_date"] == "2026-07-10"


def test_as_of_no_data_that_day_flags_false(tmp_path):
    _seed(tmp_path, [
        {"id": "a", "time": "2026-07-10 09:00:00", "title": "x", "content": "", "source": "em"},
    ])
    r = compat._news_payload(_req(tmp_path), as_of="2026-07-15")
    assert r["has_requested_date_data"] is False, "该日无数据应标 False(触发前端'已显示最近可用'提示)"
    assert {i["id"] for i in r["items"]} == {"a"}, "回退显示截止该日的最新(07-10)"


def test_empty_as_of_returns_all_latest(tmp_path):
    _seed(tmp_path, [
        {"id": "a", "time": "2026-07-10 09:00:00", "title": "x", "content": "", "source": "em"},
        {"id": "b", "time": "2026-07-20 09:00:00", "title": "y", "content": "", "source": "em"},
    ])
    r = compat._news_payload(_req(tmp_path), as_of="")
    assert {i["id"] for i in r["items"]} == {"a", "b"}
    assert r["has_requested_date_data"] is True


def test_limit_honored(tmp_path):
    rows = [{"id": f"n{i}", "time": f"2026-07-20 09:{i:02d}:00", "title": "x",
             "content": "", "source": "em"} for i in range(50)]
    _seed(tmp_path, rows)
    r = compat._news_payload(_req(tmp_path), as_of="", limit=10)
    assert len(r["items"]) == 10, "limit 应生效(原被忽略恒200)"
