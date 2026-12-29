"""均线按周期从短到长递减的示例。"""

import polars as pl

META = {
    "id": "example_bullish_alignment",
    "name": "均线多头排列 · 示例",
    "description": "MA5 高于 MA10，MA10 高于 MA20，MA20 高于 MA60。",
    "tags": ["均线"],
    "public_example": True,
    "order_by": "change_pct",
}

EXIT_SIGNALS = ["signal_ma_dead_5_20"]


def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    return (
        (pl.col("ma5") > pl.col("ma10"))
        & (pl.col("ma10") > pl.col("ma20"))
        & (pl.col("ma20") > pl.col("ma60"))
    )
