from __future__ import annotations

import logging
from datetime import date

import polars as pl

from app.services import overview_daily_factors as odf


def _full_df(n=3500):
    return pl.DataFrame({"symbol": [f"{i:06d}" for i in range(n)], "ma5": [1.0] * n,
                         "ma20": [1.0] * n, "ma60": [1.0] * n})


class _Svc:
    def __init__(self, by_day):
        self.by_day = by_day
        self.loaded = []

    def _load_enriched_for_date(self, d):
        self.loaded.append(d.isoformat())
        v = self.by_day[d.isoformat()]
        if isinstance(v, Exception):
            raise v
        return v


def _dirs(tmp_path, days):
    for d in days:
        (tmp_path / "kline_daily_enriched" / f"date={d}").mkdir(parents=True)


def test_expected_prev_day_ok(tmp_path):
    _dirs(tmp_path, ["2026-10-13", "2026-10-14"])
    svc = _Svc({"2026-10-14": _full_df(), "2026-10-13": _full_df()})
    r = odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert r["status"] == "ok" and r["day"] == "2026-10-14" and r["df"] is not None


def test_empty_latest_dir_falls_back_and_is_marked_stale(tmp_path):
    _dirs(tmp_path, ["2026-10-13", "2026-10-14"])
    svc = _Svc({"2026-10-14": pl.DataFrame(), "2026-10-13": _full_df()})
    r = odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert r["status"] == "stale" and r["day"] == "2026-10-13"
    assert "2026-10-14" in r["reason"] and r["tried"][0]["reason"] == "0 行"


def test_sparse_and_null_indicator_days_are_rejected(tmp_path):
    _dirs(tmp_path, ["2026-10-12", "2026-10-13", "2026-10-14"])
    nulls = _full_df().with_columns(pl.lit(None, dtype=pl.Float64).alias("ma60"))
    svc = _Svc({"2026-10-14": _full_df(100), "2026-10-13": nulls, "2026-10-12": _full_df()})
    r = odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert r["day"] == "2026-10-12" and r["status"] == "stale"
    reasons = [t["reason"] for t in r["tried"]]
    assert any("稀疏" in x for x in reasons) and any("ma60" in x for x in reasons)


def test_load_exception_is_logged_not_swallowed(tmp_path, caplog):
    _dirs(tmp_path, ["2026-10-13", "2026-10-14"])
    svc = _Svc({"2026-10-14": MemoryError("boom"), "2026-10-13": _full_df()})
    with caplog.at_level(logging.WARNING):
        r = odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert r["day"] == "2026-10-13"
    assert any("加载 2026-10-14" in m and "boom" in m for m in caplog.messages), "异常必须落日志"
    assert "加载失败" in r["tried"][0]["reason"]


def test_none_qualifies_is_unavailable_with_reason(tmp_path):
    _dirs(tmp_path, ["2026-10-13", "2026-10-14"])
    svc = _Svc({"2026-10-14": pl.DataFrame(), "2026-10-13": _full_df(50)})
    r = odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert r["status"] == "unavailable" and r["df"] is None and r["day"] is None
    assert "2026-10-14" in r["reason"] and "2026-10-13" in r["reason"]


def test_today_dir_is_never_a_candidate(tmp_path):
    _dirs(tmp_path, ["2026-10-14", "2026-10-15"])
    svc = _Svc({"2026-10-14": _full_df(), "2026-10-15": _full_df()})
    odf.pick_prev_complete_day(svc, tmp_path, date(2026, 10, 15), date(2026, 10, 14))
    assert "2026-10-15" not in svc.loaded


def test_recap_block_says_missing_instead_of_zero():
    from app.services.market_recap import _build_breadth_block
    ov = {"breadth": {"up": 600, "down": 5400, "flat": 100, "up_pct": 10.0}, "amount": {"total": 1e12},
          "limit": {"limit_up": 29, "broken": 0, "limit_down": 14, "seal_rate": 100, "max_boards": 5, "tiers": []},
          "trend": {"above_ma5_pct": 0, "above_ma20_pct": 0, "above_ma60_pct": 0},
          "activity": {"avg_turnover": 3.0, "vol_ratio": 1.0},
          "daily_factors": {"as_of_used": None, "status": "unavailable", "reason": "x"}}
    txt = _build_breadth_block(ov)
    assert "均线站位: 数据缺失" in txt and "炸板数、封板率: 数据缺失" in txt and "量比5日均 数据缺失" in txt
    assert "MA5 0%" not in txt and "封板率 100%" not in txt


def test_legacy_quote_channel_is_unavailable_in_biying_mode():
    from app.datacore.client import legacy_quote_channel_available
    assert legacy_quote_channel_available() is False
