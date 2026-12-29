'bug3 回归: enriched 数据必须如实标记复权口径, 不能靠列名/文档假设'
from __future__ import annotations

from datetime import date

import polars as pl

from app.indicators.pipeline import (
    ENRICHED_COLUMNS,
    ENRICHED_STORAGE_COLS,
    _prepare_adjusted,
    _select_storage_cols,
    compute_enriched,
    compute_enriched_single,
)


def _raw() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["600001", "600001", "600001"],
        "date": [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)],
        "open": [10.0, 10.1, 10.2],
        "high": [10.5, 10.6, 10.7],
        "low": [9.8, 9.9, 10.0],
        "close": [10.2, 10.3, 10.4],
        "volume": [1000, 1100, 1200],
        "amount": [10200.0, 11330.0, 12480.0],
    })


def _factors() -> pl.DataFrame:

    return pl.DataFrame({"symbol": ["600001"], "trade_date": [date(2026, 6, 2)],
                         "ex_factor": [0.9]})


def test_no_factors_is_labeled_raw_and_matches_raw_prices():
    """Biying 默认路径的真实情况: 无因子 → 如实标 raw, 且 OHLC 数值与 raw_* 完全相同

    (证明此前"前复权"的说法失实 —— 数据其实没被复权过)。
    """
    prepared = _prepare_adjusted(_raw(), factors=None)
    assert prepared["adjustment_status"].to_list() == ["raw"] * 3
    assert prepared["close"].to_list() == prepared["raw_close"].to_list()
    assert prepared["high"].to_list() == prepared["raw_high"].to_list()
    assert prepared["low"].to_list() == prepared["raw_low"].to_list()


def test_with_factors_is_labeled_forward_adjusted_and_changes_prices():
    '有因子(未来非 Biying 数据源, 或必盈补上因子)时: 标 forward_adjusted,'
    prepared = _prepare_adjusted(_raw(), factors=_factors())
    assert prepared["adjustment_status"].to_list() == ["forward_adjusted"] * 3

    row1 = prepared.filter(pl.col("date") == date(2026, 6, 1)).to_dicts()[0]
    assert row1["close"] != row1["raw_close"], "有因子时历史价格应该被前复权调整, 不该和raw相同"


def test_adjustment_status_survives_storage_column_selection():
    """写 parquet 前的列裁剪(_select_storage_cols)不能把这一列漏掉,

    否则加了也白加 —— 落盘数据依然读不到真实口径。
    """
    full = compute_enriched(_raw(), factors=None)
    assert "adjustment_status" in full.columns
    storage = _select_storage_cols(full)
    assert "adjustment_status" in storage.columns
    assert storage["adjustment_status"].to_list() == ["raw"] * 3


def test_compute_enriched_single_labels_raw():
    """Free 用户即时单股路径(compute_enriched_single)从不传因子, 必须如实标 raw,

    不能因为是另一条代码路径就漏标。
    """
    out = compute_enriched_single(_raw())
    assert "adjustment_status" in out.columns
    assert set(out["adjustment_status"].to_list()) == {"raw"}


def test_enriched_columns_metadata_registers_adjustment_status():
    """列清单/存储列表要能反映新字段的存在, 否则 AI/开发者查 ENRICHED_COLUMNS

    仍然查不到这一列, 文档跟代码继续脱节。
    """
    assert "adjustment_status" in ENRICHED_STORAGE_COLS
    assert "adjustment_status" in ENRICHED_COLUMNS

    for col in ("open", "high", "low", "close"):
        desc = ENRICHED_COLUMNS[col]
        assert "adjustment_status" in desc, f"{col} 的说明仍未指向真实复权口径: {desc}"
