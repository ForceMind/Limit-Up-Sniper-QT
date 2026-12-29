'分钟同时刻量比 + 异动分级(TideSonar移植)'
from __future__ import annotations

import logging
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)
_baseline: dict | None = None


def _load_baseline(data_dir) -> dict:
    global _baseline
    if _baseline is not None:
        return _baseline
    p = Path(data_dir) / "minute_vol_baseline.parquet"
    if not p.exists():
        _baseline = {}
        return _baseline
    try:
        df = pl.read_parquet(p)
        _baseline = {(r["symbol"], r["tm"]): r["base_vol"] for r in df.to_dicts()}
    except Exception as e:
        logger.warning("分钟量能基线加载失败: %s", e)
        _baseline = {}
    return _baseline


def minute_vol_ratio(data_dir, code: str, tm: str, cur_vol: float) -> float | None:
    """当前分钟量比(同时刻基线)。tm='HH:MM'。无基线返回 None。"""
    base = _load_baseline(data_dir).get((code, tm))
    if not base or base <= 0:
        return None
    return round(cur_vol / base, 2)


def amount_threshold(index_code: str = "") -> float:
    """异动最低成交额门槛(按指数成分分级, TideSonar)。"""
    if "2000" in index_code:
        return 3_000_000.0     # 微盘
    if "1000" in index_code:
        return 10_000_000.0
    return 20_000_000.0        # HS300/ZZ500 权重
