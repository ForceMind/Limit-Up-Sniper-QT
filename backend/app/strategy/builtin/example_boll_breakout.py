"""公开技术指标示例。"""

import polars as pl

META = {
    "id": "example_boll_breakout",
    "name": "布林上轨突破 · 示例",
    "description": "收盘价高于布林上轨。可选最低量比条件。",
    "tags": ['布林带', '突破'],
    "public_example": True,
    "params": [
        {"id": "vol_ratio_min", "label": "最低量比（0 为停用）", "type": "float",
         "default": 0.0, "min": 0.0, "max": 5.0, "step": 0.1},
    ],
    "order_by": "change_pct",
}

ENTRY_SIGNALS = ["signal_boll_breakout_upper"]
EXIT_SIGNALS = ["signal_boll_breakdown_lower"]


def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    signal = pl.col("signal_boll_breakout_upper").fill_null(False)
    vol_min = params.get("vol_ratio_min", 0.0)
    return signal & (pl.col("vol_ratio_5d") >= vol_min) if vol_min else signal
