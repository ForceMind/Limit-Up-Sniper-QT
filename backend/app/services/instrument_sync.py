'标的维表同步服务'
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

_EXCHANGES = ["SH", "SZ", "BJ"]


def _flatten_instruments(items: list[dict]) -> list[dict]:
    """把 SDK 返回的 Instrument 列表 flatten 成扁平行。"""
    rows = []
    for item in items:
        row = {
            "symbol": item.get("symbol"),
            "name": item.get("name"),
            "code": item.get("code"),
            "exchange": item.get("exchange"),
            "region": item.get("region"),
            "type": item.get("type"),
        }
        ext = item.get("ext") or {}
        row["listing_date"] = ext.get("listing_date")
        row["total_shares"] = ext.get("total_shares")
        row["float_shares"] = ext.get("float_shares")
        row["tick_size"] = ext.get("tick_size")
        row["limit_up"] = ext.get("limit_up")
        row["limit_down"] = ext.get("limit_down")
        rows.append(row)
    return rows


def sync_instruments(data_dir: Path) -> int:
    """全量同步标的维表 → data/instruments/instruments.parquet。

    返回写入的行数。
    """
    # 走数据源无关的 provider 抽象(默认 Biying)。
    from app.config import settings
    from app.data_providers.registry import get_provider

    provider = get_provider(getattr(settings, "data_provider", "biying"))
    try:
        df = provider.get_instruments("stock")
    except Exception as e:
        logger.warning("行情源拉取个股维表失败: %s", e)
        return 0

    if df is None or df.is_empty():
        return 0

    df = df.with_columns(pl.lit(date.today()).alias("as_of"))

    out = data_dir / "instruments" / "instruments.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    # 保留旧表的 float_shares/total_shares(必盈 instruments 接口不返回股本; sync_floats
    # 反推回填的值曾被每日全量覆盖冲掉 → enriched 换手率全 None → 活跃换手榜空)。
    # 新值非空优先, 新值空继承旧值。
    if out.exists():
        try:
            old = pl.read_parquet(out)
            for col in ("float_shares", "total_shares"):
                if col in old.columns and old[col].drop_nulls().len() > 0:
                    keep = (old.select("symbol", pl.col(col).alias(f"_old_{col}"))
                            .unique(subset=["symbol"]))
                    if col not in df.columns:
                        df = df.with_columns(pl.lit(None).cast(pl.Float64).alias(col))
                    df = df.join(keep, on="symbol", how="left").with_columns(
                        pl.coalesce(pl.col(col), pl.col(f"_old_{col}")).alias(col)
                    ).drop(f"_old_{col}")
        except Exception as e:
            logger.warning("instruments 股本继承失败(继续全量覆盖): %s", e)
    tmp = out.with_suffix(".parquet.tmp")     # 原子写
    df.write_parquet(tmp)
    tmp.replace(out)

    logger.info("个股维表同步完成: %d 行 → %s", df.height, out)
    return df.height


def enrich_names_from_quotes(
    data_dir: Path,
    quotes_data: list[dict],
) -> int:

    if not quotes_data:
        return 0

    # 构建 symbol → name 映射
    name_map: dict[str, str] = {}
    for q in quotes_data:
        symbol = q.get("symbol", "")
        ext = q.get("ext") or {}
        name = ext.get("name") or q.get("name", "")
        if symbol and name:
            name_map[symbol] = name

    if not name_map:
        return 0

    inst_path = data_dir / "instruments" / "instruments.parquet"
    if not inst_path.exists():
        return 0

    df = pl.read_parquet(inst_path)

    # 只更新空 name 的行
    updates = pl.DataFrame({
        "symbol": list(name_map.keys()),
        "_new_name": list(name_map.values()),
    })
    df = df.join(updates, on="symbol", how="left")
    df = df.with_columns(
        pl.when(pl.col("name").is_null() | (pl.col("name") == ""))
        .then(pl.col("_new_name"))
        .otherwise(pl.col("name"))
        .alias("name"),
    ).drop("_new_name")

    df.write_parquet(inst_path)
    logger.info("已从 quotes 行情补充个股名称: %d 个", len(name_map))
    return len(name_map)
