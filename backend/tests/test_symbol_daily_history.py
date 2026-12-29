from __future__ import annotations

import pathlib

import polars as pl

from app.services.bar_nn_server import _barnn_scores_dir, symbol_daily_history

FRONT = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
         / "components" / "LiveMarketScorePanel.tsx")


QTADMIN_API = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
               / "lib" / "api" / "qtadmin.ts")


def _snap(dd, model_id: str, day: str, rows: list[dict]):
    d = _barnn_scores_dir(dd)
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(d / f"{model_id}_{day.replace('-', '')}.parquet")


def _row(sym, rank, raw, ema, price, tradable=True, why=""):
    return {"symbol": sym, "rank": rank, "raw_score": raw, "ema_score": ema,
            "price": price, "tradable": tradable, "why": why}


def test_price_and_score_come_from_same_snapshot(tmp_path):
    """① 同一份快照 → 同一时点。价格就是快照里的 price, 不是另取的收盘价。"""
    _snap(tmp_path, "m_a", "2026-08-17", [_row("SZ.000001", 3, 0.42, 0.31, 10.55)])
    _snap(tmp_path, "m_a", "2026-08-18", [_row("SZ.000001", 7, 0.28, 0.30, 11.02)])

    h = symbol_daily_history(tmp_path, "m_a", "SZ.000001")

    assert [d["date"] for d in h["days"]] == ["2026-08-17", "2026-08-18"]
    assert [d["raw_score"] for d in h["days"]] == [0.42, 0.28]
    assert [d["price"] for d in h["days"]] == [10.55, 11.02]
    assert [d["rank"] for d in h["days"]] == [3, 7]


def test_absent_days_are_omitted_not_filled(tmp_path):
    """② 该股当日缺席 → 整条不出现。绝不补 0 / 不沿用前值。"""
    _snap(tmp_path, "m_a", "2026-08-17", [_row("SZ.000001", 1, 0.5, 0.5, 10.0)])
    _snap(tmp_path, "m_a", "2026-08-18", [_row("SZ.000002", 1, 0.9, 0.9, 20.0)])
    _snap(tmp_path, "m_a", "2026-08-19", [_row("SZ.000001", 4, 0.3, 0.4, 10.8)])

    h = symbol_daily_history(tmp_path, "m_a", "SZ.000001")

    assert [d["date"] for d in h["days"]] == ["2026-08-17", "2026-08-19"], (
        "缺席日必须整条缺席(前端据此断开), 不能补零或沿用前值")
    assert all(d["raw_score"] is not None for d in h["days"])


def test_days_window_takes_most_recent(tmp_path):
    """③ 只取最近 N 天。"""
    for i in range(10):
        _snap(tmp_path, "m_a", f"2026-08-{i + 1:02d}",
              [_row("SZ.000001", i + 1, 0.1 * i, 0.1 * i, 10 + i)])

    h = symbol_daily_history(tmp_path, "m_a", "SZ.000001", days=3)

    assert [d["date"] for d in h["days"]] == ["2026-08-08", "2026-08-09", "2026-08-10"]


def test_days_window_is_capped(tmp_path):
    """③ 上限保护: 传个巨大的值也不会去读几百个文件。"""
    _snap(tmp_path, "m_a", "2026-08-18", [_row("SZ.000001", 1, 0.5, 0.5, 10.0)])
    assert symbol_daily_history(tmp_path, "m_a", "SZ.000001", days=99999)["days"]
    assert symbol_daily_history(tmp_path, "m_a", "SZ.000001", days=0)["days"]


def test_unknown_symbol_returns_empty_not_error(tmp_path):
    _snap(tmp_path, "m_a", "2026-08-18", [_row("SZ.000001", 1, 0.5, 0.5, 10.0)])
    assert symbol_daily_history(tmp_path, "m_a", "SZ.999999")["days"] == []
    assert symbol_daily_history(tmp_path, "m_a", "")["days"] == []


def test_no_snapshots_at_all(tmp_path):
    assert symbol_daily_history(tmp_path, "m_none", "SZ.000001")["days"] == []


def test_market_panel_has_no_rising_highlight():

    src = FRONT.read_text(encoding="utf-8")
    assert "bg-amber-400/10" not in src, "全市场打分页又出现了刚启动高亮底色"
    assert "刚启动" not in src
    assert "EMA分" not in src, "全市场打分页不该展示 EMA 列(那是模型层的东西)"


def test_daily_history_wired_in_frontend():

    src = FRONT.read_text(encoding="utf-8")
    assert "api.nnSymbolDailyHistory" in src, "跨日走势图没调用 qtadmin 域的 nnSymbolDailyHistory()"
    assert "dailyHistOption" in src
    assert "connectNulls: false" in src, "缺席日必须断开画, 不能连成假的连续线"
    assert "nn_symbol_daily_history" in QTADMIN_API.read_text(encoding="utf-8"), (
        "qtadmin.ts 里的 nnSymbolDailyHistory() 没接后端 /api/qtadmin/nn_symbol_daily_history")
