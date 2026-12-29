"""公开技术指标示例。"""

import polars as pl

META = {
    "id": "example_macd_golden",
    "name": "MACD 金叉 · 示例",
    "description": "MACD 线向上穿过信号线。可选最低量比条件。",
    "tags": ['MACD', '金叉'],
    "public_example": True,
    "params": [
        {"id": "vol_ratio_min", "label": "最低量比（0 为停用）", "type": "float",
         "default": 0.0, "min": 0.0, "max": 5.0, "step": 0.1},
    ],
    "order_by": "change_pct",
}

ENTRY_SIGNALS = ["signal_macd_golden"]
EXIT_SIGNALS = ["signal_macd_dead"]


def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    signal = pl.col("signal_macd_golden").fill_null(False)
    vol_min = params.get("vol_ratio_min", 0.0)
    return signal & (pl.col("vol_ratio_5d") >= vol_min) if vol_min else signal
