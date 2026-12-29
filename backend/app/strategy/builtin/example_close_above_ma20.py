"""与选股预设共用收盘价高于 MA20 的判定。"""

import polars as pl

from app.services.screener import PRESET_STRATEGIES

_ID = "example_close_above_ma20"
_PRESET = PRESET_STRATEGIES[_ID]
META = {
    "id": _ID,
    "name": _PRESET["name"],
    "description": _PRESET["description"],
    "tags": ["均线"],
    "public_example": True,
    "order_by": _PRESET["order_by"],
    "descending": _PRESET["descending"],
}

EXIT_SIGNALS = ["signal_ma20_breakdown"]


def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    return _PRESET["filter"]
