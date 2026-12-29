'流通股本反推服务(必盈无股本字段的补齐方案)'
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

import polars as pl

from app.data_providers.registry import get_provider


def _provider():
    from app.config import settings
    return get_provider(getattr(settings, "data_provider", "biying"))


def _eod_3t(code: str, ymd: str = "") -> float | None:

    data = _provider().get_indicators(code, lt=8)
    if not data:
        return None
    for x in reversed(data):
        if isinstance(x, dict) and str(x.get("t") or "").endswith("15:00:00"):
            return x.get("3t")
    last = data[-1]
    return last.get("3t") if isinstance(last, dict) else None


def backfill_float_shares(
    vol3_by_code: dict[str, float],
    anchor_ymd: str,
    max_workers: int = 25,
) -> dict[str, float]:
    """反推流通股本(单位: 股)。

    vol3_by_code: {code: 锚定日及前2日成交量之和(手)} — 由调用方从 kline_daily 取。
    返回 {code: float_shares(股)}。
    """
    if not vol3_by_code or not _provider().license:
        return {}
    out: dict[str, float] = {}

    def _one(code: str) -> tuple[str, float | None]:
        t3 = _eod_3t(code, anchor_ymd)
        if t3 and t3 > 0:
            return code, vol3_by_code[code] / (t3 / 100.0) * 100.0  # 手→股
        return code, None

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for fut in as_completed({ex.submit(_one, c): c for c in vol3_by_code}):
            code, fl = fut.result()
            if fl:
                out[code] = fl
    return out


def merge_into_instruments(data_dir, floats: dict[str, float]) -> int:
    """把 float_shares 合并进 instruments.parquet(供富化管线算换手率)。返回更新的行数。"""
    from pathlib import Path

    path = Path(data_dir) / "instruments" / "instruments.parquet"
    if not path.exists() or not floats:
        return 0
    df = pl.read_parquet(path)
    fdf = pl.DataFrame({"symbol": list(floats.keys()), "float_shares": list(floats.values())})
    if "float_shares" in df.columns:
        df = df.drop("float_shares")
    df = df.join(fdf, on="symbol", how="left")
    df.write_parquet(path)
    return int(fdf.height)
