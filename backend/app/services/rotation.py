"""行业和概念的涨幅排名，以及行业名次变动。"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

# 缓存成功读取的行业与概念数据。
_CACHE_TTL = 300.0
_industry_cache: dict = {"key": None, "ts": 0.0, "data": None}
# 按数据目录及板块类型缓存。
_sector_cache: dict[tuple[str, str], tuple[float, pl.DataFrame]] = {}


_LATEST_PCT_SQL = """SELECT symbol, date, close, pct, rn FROM (
     SELECT symbol, date, close,
            (close / LAG(close) OVER (PARTITION BY symbol ORDER BY date) - 1) * 100 AS pct,
            ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
     FROM kline_daily
   ) WHERE rn <= 2 AND pct IS NOT NULL"""
_latest_entry: tuple | None = None   # (repo, data_dir, ts, rows); 整体替换, 读到的一定是一致的一组
_latest_lock = threading.Lock()
_REFRESH_REUSE_S = 5.0               # force(SWR 后台刷新): 缓存不足 5s 就复用 —— rotation+sectors×2 同一批刷新只查一次


def _latest_pct_rows(repo, data_dir, *, force: bool = False) -> tuple:
    '各股最近两个交易日的 (symbol, date, close, pct, rn), rn=1 为最新日, 只含 pct 非空的行'
    global _latest_entry
    key = str(data_dir)
    limit = _REFRESH_REUSE_S if force else _CACHE_TTL

    def _fresh():
        e = _latest_entry
        if e is not None and e[0] is repo and e[1] == key and time.time() - e[2] < limit:
            return e[3]
        return None

    rows = _fresh()
    if rows is not None:
        return rows
    with _latest_lock:
        rows = _fresh()
        if rows is not None:
            return rows
        rows = tuple(repo.execute_all(_LATEST_PCT_SQL))
        if rows:
            _latest_entry = (repo, key, time.time(), rows)
        return rows


def _industry_map(data_dir, *, force: bool = False) -> pl.DataFrame:
    """symbol → 一级行业(同花顺行业首段)。force=True 跳过命中直接重读(SWR 后台刷新用)。"""
    key = str(data_dir)
    now = time.time()
    if (not force and _industry_cache["data"] is not None and _industry_cache["key"] == key
            and now - _industry_cache["ts"] < _CACHE_TTL):
        return _industry_cache["data"]
    base = Path(data_dir) / "ext_data" / "ext_hy_ths"
    cands = list(base.glob("*.parquet")) + list(base.glob("**/*.parquet"))
    if not cands:
        return pl.DataFrame()
    try:
        df = pl.read_parquet(cands[0])
    except Exception:
        return pl.DataFrame()
    sym_col = "code" if "code" in df.columns else ("symbol" if "symbol" in df.columns else None)
    ind_col = next((c for c in df.columns if "行业" in c), None)
    if not sym_col or not ind_col:
        return pl.DataFrame()
    out = (
        df.select([
            pl.col(sym_col).cast(pl.Utf8).str.slice(0, 6).alias("symbol"),
            pl.col(ind_col).cast(pl.Utf8).str.split("-").list.first().alias("industry"),
        ])
        .filter(pl.col("industry").is_not_null() & (pl.col("industry") != ""))
        .unique("symbol")
    )
    _industry_cache.update(key=key, ts=now, data=out)
    return out


def detect_rotation(repo, data_dir, top_n: int = 8, *, force: bool = False) -> dict:
    """比较最近两个交易日的行业平均涨幅名次。"""
    return _detect_rotation_impl(repo, data_dir, top_n, force=force)


def _sector_map(data_dir, kind: str, strict: bool = False, *, force: bool = False) -> pl.DataFrame:
    "symbol → 板块(kind='industry'|'concept')首段, 多概念展开多行"
    norm = "industry" if kind == "industry" else "concept"
    key = (str(data_dir), norm)
    now = time.time()
    ent = None if force else _sector_cache.get(key)
    if ent is not None and now - ent[0] < _CACHE_TTL:
        return ent[1]
    folder = "ext_hy_ths" if norm == "industry" else "ext_gn_ths"
    base = Path(data_dir) / "ext_data" / folder
    cands = list(base.glob("*.parquet")) + list(base.glob("**/*.parquet"))
    if not cands:
        return pl.DataFrame()
    try:
        df = pl.read_parquet(cands[0])
    except Exception:
        if strict:
            raise
        return pl.DataFrame()
    sym_col = "code" if "code" in df.columns else ("symbol" if "symbol" in df.columns else None)
    tag_col = next((c for c in df.columns if ("行业" in c or "概念" in c)), None)
    if not sym_col or not tag_col:
        return pl.DataFrame()
    out = (
        df.select([
            pl.col(sym_col).cast(pl.Utf8).str.slice(0, 6).alias("symbol"),
            # 概念标签用「;」分隔(如"比亚迪概念;新能源汽车;融资融券"), 行业用「-」层级分隔。
            # 旧代码只按「-」拆 → 概念整串被当成一个"板块"(概念榜全是无意义拼接串)。
            # 统一把 ;；,，、 归一化为「-」再拆, 概念/行业都正确聚合。
            pl.col(tag_col).cast(pl.Utf8)
            .str.replace_all(r"[;；,，、]", "-")
            .str.split("-").alias("tags"),
        ])
        .explode("tags")
        .rename({"tags": "sector"})
        .filter(pl.col("sector").is_not_null() & (pl.col("sector") != ""))
    )
    if len(_sector_cache) >= 16:            # 防御: 正常只有 2 个槽(测试里 data_dir 多变才会涨)
        _sector_cache.clear()
    _sector_cache[key] = (now, out)
    return out


def sector_ranking(repo, data_dir, kind: str = "industry", top_n: int = 12, *,
                   force: bool = False) -> dict:
    """当日板块涨幅排行(概念/行业分析下放用户端): 板块均涨幅 top/bottom。"""
    smap = _sector_map(data_dir, kind, force=force)
    if smap.is_empty():
        return {"available": False, "kind": kind,
                "hint": f"{'行业' if kind == 'industry' else '概念'}表未同步(后台分析页「获取数据」)"}
    try:
        rows = [(r[0], r[3]) for r in _latest_pct_rows(repo, data_dir, force=force) if r[4] == 1]
    except Exception:
        rows = []
    if not rows:
        return {"available": False, "kind": kind, "hint": "日K数据不足"}
    df = pl.DataFrame([{"symbol": r[0], "pct": float(r[1])} for r in rows])
    j = df.join(smap, on="symbol", how="inner")
    if j.is_empty():
        return {"available": False, "kind": kind, "hint": "板块映射与行情无交集"}
    agg = (j.group_by("sector")
           .agg([pl.col("pct").mean().round(2).alias("chg"), pl.len().alias("count")])
           .filter(pl.col("count") >= 2)
           .sort("chg", descending=True))
    items = agg.to_dicts()
    return {"available": True, "kind": kind,
            "top": items[:top_n], "bottom": items[-top_n:][::-1]}


def _detect_rotation_impl(repo, data_dir, top_n: int = 8, *, force: bool = False) -> dict:
    ind = _industry_map(data_dir, force=force)
    if ind.is_empty():
        return {"available": False,
                "hint": "行业表未同步: 后台「行业分析」页点「获取数据」拉取同花顺行业映射后即可用"}

    try:
        rows = _latest_pct_rows(repo, data_dir, force=force)
    except Exception as e:
        logger.info("rotation K线查询失败: %s", e)
        rows = []
    if not rows:
        return {"available": False, "hint": "日K数据不足(需至少3个交易日)"}

    df = pl.DataFrame(
        [{"symbol": r[0], "date": str(r[1]), "pct": float(r[3])} for r in rows])
    dates = sorted(df["date"].unique().to_list(), reverse=True)
    if len(dates) < 2:
        return {"available": False, "hint": "需要至少两个交易日的行情"}
    d_today, d_prev = dates[0], dates[1]

    joined = df.join(ind, on="symbol", how="inner")
    if joined.is_empty():
        return {"available": False, "hint": "行业映射与行情无交集(检查行业表同步)"}

    agg = (
        joined.filter(pl.col("pct").is_finite() & pl.col("date").is_in([d_today, d_prev]))
        .group_by(["industry", "date"])
        .agg([pl.col("pct").mean().alias("chg"), pl.len().alias("count")])
    )
    # 只比较两日均有行情的行业，避免缺失行业被视作零涨幅或末位。
    comparable = agg.group_by("industry").len().filter(pl.col("len") == 2).get_column("industry")
    if comparable.is_empty():
        return {"available": False, "hint": "没有连续两日均有行情的行业"}
    ranked = (
        agg.join(comparable.to_frame(), on="industry", how="inner")
        .with_columns(pl.col("chg").rank(method="min", descending=True).over("date").alias("rank"))
    )
    today = ranked.filter(pl.col("date") == d_today)
    previous = ranked.filter(pl.col("date") == d_prev)
    joined_ranks = today.join(previous.select("industry", "rank", "chg"), on="industry", suffix="_prev")
    items = [
        {
            "industry": row["industry"],
            "chg_today": round(row["chg"], 2),
            "chg_prev": round(row["chg_prev"], 2),
            "rank_today": row["rank"],
            "rank_prev": row["rank_prev"],
            "rank_delta": row["rank_prev"] - row["rank"],
            "count": row["count"],
        }
        for row in joined_ranks.iter_rows(named=True)
    ]
    rising = sorted(
        (row for row in items if row["rank_delta"] > 0),
        key=lambda row: (-row["rank_delta"], row["industry"]),
    )[:top_n]
    falling = sorted(
        (row for row in items if row["rank_delta"] < 0),
        key=lambda row: (row["rank_delta"], row["industry"]),
    )[:top_n]
    return {
        "available": True,
        "method": "mean_return_rank_change",
        "as_of": d_today,
        "prev_date": d_prev,
        "industries": len(items),
        "rank_rising": rising,
        "rank_falling": falling,
        "inflow": rising,
        "outflow": falling,
        "shifts": [
            {"from": before["industry"], "to": after["industry"],
             "note": f'{before["industry"]} → {after["industry"]}（涨幅名次变化）'}
            for before, after in zip(falling, rising)
        ],
    }
