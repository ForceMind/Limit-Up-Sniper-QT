"""RSI 超卖区与阳线示例。"""

import polars as pl

META = {
    "id": "example_oversold_bounce",
    "name": "RSI 超卖反弹 · 示例",
    "description": "14 日 RSI 低于设定值且当日收盘价高于开盘价。",
    "tags": ["RSI", "超卖"],
    "public_example": True,
    "params": [
        {"id": "rsi_max", "label": "RSI 上限", "type": "float",
         "default": 30.0, "min": 10.0, "max": 50.0, "step": 1.0},
        {"id": "vol_ratio_min", "label": "最低量比（0 为停用）", "type": "float",
         "default": 0.0, "min": 0.0, "max": 5.0, "step": 0.1},
    ],
    "order_by": "rsi_14",
    "descending": False,
}

EXIT_SIGNALS = ["signal_ma20_breakdown"]


def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    signal = (pl.col("rsi_14") < params.get("rsi_max", 30.0)) & (
        pl.col("close") > pl.col("open")
    )
    vol_min = params.get("vol_ratio_min", 0.0)
    return signal & (pl.col("vol_ratio_5d") >= vol_min) if vol_min else signal
