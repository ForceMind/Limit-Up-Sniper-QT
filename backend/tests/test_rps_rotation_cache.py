from __future__ import annotations

import types
from datetime import date, timedelta

import polars as pl
import pytest

from app.services import rps_rotation as rr

TODAY = date(2026, 8, 4)


N_DAYS = 40


def _fake_repo():
    hist = pl.DataFrame({"date": [TODAY], "symbol": ["600000"]})
    dates = [TODAY - timedelta(days=i) for i in range(N_DAYS)]
    rows = []
    for i, d in enumerate(dates):
        rows.append({"symbol": "600000", "date": d, "change_pct": 0.01 * (i % 5)})
        rows.append({"symbol": "600001", "date": d, "change_pct": -0.01 * (i % 3)})

    def _get_enriched_range(start, end, columns=None):


        return pl.DataFrame(rows).filter(
            (pl.col("date") >= start) & (pl.col("date") <= end)
        ).select(columns) if columns else pl.DataFrame(rows)

    return types.SimpleNamespace(
        _enriched_history_cache=hist,
        get_enriched_range=_get_enriched_range,
    )


@pytest.fixture(autouse=True)
def _fake_concept_map(monkeypatch):
    """绕开 ExtConfigStore 真实文件读取, 两只票都挂在同一个概念下。"""
    map_df = pl.DataFrame({"_sym_up": ["600000", "600001"], "concept": ["测试概念", "测试概念"]})
    monkeypatch.setattr(rr, "_load_concept_map_df", lambda repo: (map_df, 1))
    rr.invalidate_cache()
    yield
    rr.invalidate_cache()


def test_small_days_request_does_not_truncate_later_large_days_request():
    """先请求7天(建缓存), 再请求30天(TTL内命中缓存)——第二次必须能拿到满额
    30天数据(合成数据有40天可用, 够), 不能被第一次的7天"污染"截断成不足30天。"""
    repo = _fake_repo()

    first = rr.build_rps_rotation(repo, days=7)
    assert len(first["dates"]) == 7

    second = rr.build_rps_rotation(repo, days=30)
    assert len(second["dates"]) == 30, (
        f"缓存污染复现: 第二次30天请求只拿到{len(second['dates'])}天"
        f"(预期30天, 说明复用了第一次7天请求建的残缺缓存)"
    )


def test_large_then_small_days_request_both_correct():
    """反过来: 先30天再7天, 也不能互相影响。"""
    repo = _fake_repo()

    first = rr.build_rps_rotation(repo, days=30)
    assert len(first["dates"]) == 30

    second = rr.build_rps_rotation(repo, days=7)
    assert len(second["dates"]) == 7
