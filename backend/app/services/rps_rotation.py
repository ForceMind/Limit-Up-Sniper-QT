"""按交易日排列概念平均涨幅。"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta

import polars as pl

from app.services.ext_data import ExtConfigStore
from app.services.market_overview_builder import (
    _dimension_field,
    _dimension_values,
    _read_ext_rows,
    _symbol_keys,
)

logger = logging.getLogger(__name__)

# 进程级结果缓存 (照搬 overview.py:18 的模式, TTL 拉长到 120s —— 轮动矩阵
# 不像看板那样需要近实时, 盘后数据稳定, 缓存久一点无妨)
_CACHE_TTL = 120.0
_cache: dict[str, dict] = {}
_cache_ts: dict[str, float] = {}
_MAX_DAYS = 30


def invalidate_cache() -> None:
    """清空轮动矩阵结果缓存(数据管道完成后调用, 避免返回旧数据)。"""
    _cache.clear()
    _cache_ts.clear()


def _latest_enriched_date(repo) -> date | None:
    """取 enriched 缓存里的最新交易日(矩阵的右端=最新日期)。"""
    cache = repo._enriched_history_cache
    if cache is None or cache.is_empty() or "date" not in cache.columns:
        return None
    return cache["date"].max()


def _load_concept_map_df(repo) -> tuple[pl.DataFrame, int]:
    '构建并缓存 {symbol_upper → 概念} 的已展开 polars 映射表'
    global _concept_map_cache, _concept_map_count, _concept_map_ts
    now = time.time()
    if _concept_map_cache is not None and (now - _concept_map_ts) < 600:
        return _concept_map_cache, _concept_map_count

    data_dir = repo.store.data_dir
    store = ExtConfigStore(data_dir)
    # 先收集成扁平的 (sym, concept) 行, 再一次性构造 DataFrame(比 list 列快得多)
    pairs: list[tuple[str, str]] = []
    concepts_seen: set[str] = set()

    for config in store.load_all():
        field = _dimension_field(config, "concept")
        if not field:
            continue
        for ext_row in _read_ext_rows(data_dir, config, field):
            concepts = _dimension_values(ext_row.get(field))
            if not concepts:
                continue
            keys = _symbol_keys(ext_row, config)
            for key in keys:
                for c in concepts:
                    pairs.append((key, c))
                    concepts_seen.add(c)

    if pairs:


        _concept_map_cache = pl.DataFrame(
            {"_sym_up": [p[0] for p in pairs], "concept": [p[1] for p in pairs]},
            schema={"_sym_up": pl.Utf8, "concept": pl.Utf8},
        ).unique()
        _concept_map_count = len(concepts_seen)
    else:
        _concept_map_cache = pl.DataFrame(
            schema={"_sym_up": pl.Utf8, "concept": pl.Utf8}
        )
        _concept_map_count = 0
    _concept_map_ts = now
    return _concept_map_cache, _concept_map_count


_concept_map_cache: pl.DataFrame | None = None
_concept_map_count: int = 0
_concept_map_ts: float = 0.0


def build_rps_rotation(repo, days: int = 12) -> dict:
    '构建概念涨幅轮动矩阵'
    days = max(7, min(30, days))

    # 结果缓存: 同 days(→ 同 start/end)的请求在 TTL 内直接返回
    latest = _latest_enriched_date(repo)
    if latest is None:
        return {"dates": [], "columns": {}, "concept_count": 0}

    cache_key = latest.isoformat()
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and (now - _cache_ts.get(cache_key, 0)) < _CACHE_TTL:
        # 缓存的是所有日期, 按需要的 days 截取(避免不同 days 各存一份)
        return _slice_cached(cached, days)

    # 1. 概念映射(symbol → 概念), 已缓存为 polars DataFrame
    map_df, concept_count = _load_concept_map_df(repo)
    if map_df.is_empty():
        logger.info("rps_rotation: 无概念数据 (ext_gn_ths 尚未抓取)")
        return {"dates": [], "columns": {}, "concept_count": 0}

    # 2. 取最近 N 交易日的个股 change_pct(命中内存缓存)。永远按 _MAX_DAYS 取
    #    (不是本次请求的 days)——缓存要给后续任何 days∈[7,30] 的请求切片用,
    #    按小的 days 建缓存会让大 days 的请求悄悄拿到残缺矩阵。
    start = latest - timedelta(days=_MAX_DAYS * 2 + 10)  # 日历天 ≈ 2/3 交易日, 多取余量
    df = repo.get_enriched_range(
        start, latest, columns=["symbol", "date", "change_pct"]
    )
    if df is None or df.is_empty():
        return {"dates": [], "columns": {}, "concept_count": 0}

    # 3. 把个股 symbol 映射到概念, 一只股票拆成多行(每个概念一行)
    #    symbol 大写匹配(map_df 的 _sym_up 已大写)
    df = df.with_columns(pl.col("symbol").str.to_uppercase().alias("_sym_up"))
    joined = df.join(map_df, on="_sym_up", how="inner").drop("_sym_up")

    if joined.is_empty():
        return {"dates": [], "columns": {}, "concept_count": 0}

    # 按交易日和概念计算等权平均涨幅。
    agg = joined.group_by(["date", "concept"]).agg(
        pl.col("change_pct").mean().alias("avg_pct")
    )
    # 去掉 NaN/Null(停牌等无行情的概念日)
    agg = agg.filter(pl.col("avg_pct").is_not_null() & pl.col("avg_pct").is_not_nan())

    # 5. 每个日期内按 avg_pct 降序排, 再 group_by 把每组的 (concept, avg_pct)
    #    收集成并行 list —— 一次 polars 操作拿到全部列, 避免 partition_by 的 tuple key 歧义
    agg = agg.sort(["date", "avg_pct"], descending=[False, True])
    grouped = agg.group_by("date", maintain_order=True).agg(
        pl.col("concept"), pl.col("avg_pct")
    )
    # 最新日期排最前
    grouped = grouped.sort("date", descending=True)

    columns: dict[str, list[list]] = {}
    all_dates_sorted: list[str] = []
    for row in grouped.iter_rows(named=True):
        d_str = str(row["date"])
        all_dates_sorted.append(d_str)
        columns[d_str] = list(zip(row["concept"], row["avg_pct"]))

    full = {
        "dates": [str(d) for d in all_dates_sorted],
        "columns": columns,
        "concept_count": concept_count,
    }

    # 写缓存(存全量, 按需 slice)
    _cache[cache_key] = full
    _cache_ts[cache_key] = now

    return _slice_cached(full, days)


STAGE_EMERGING = "启动期"
STAGE_ACCELERATING = "加速期"
STAGE_FADING = "退潮期"
STAGE_DORMANT = "低迷期"
STAGES = (STAGE_EMERGING, STAGE_ACCELERATING, STAGE_FADING, STAGE_DORMANT)


def classify_rotation_stages(repo, days: int = 20, limit: int = 20) -> dict:
    """调用可选阶段分类插件，公开涨幅矩阵可独立使用。"""
    from app.services.nn_resolver import PrivateModelUnavailable, private_model_callable

    try:
        classify = private_model_callable("rps_rotation", "classify_rotation_stages")
        return classify(repo, days, limit)
    except PrivateModelUnavailable:
        return {
            "available": False,
            "hint": "轮动阶段分类需要配置私有策略插件。",
            "as_of": None,
            "ref_date": None,
            "stages": {stage: [] for stage in STAGES},
            "stage_totals": {stage: 0 for stage in STAGES},
            "concept_count": 0,
        }


def _slice_cached(full: dict, days: int) -> dict:
    """从全量缓存截取最近 N 天(days)。"""
    dates_all = full["dates"]
    if len(dates_all) <= days:
        return full
    keep_dates = dates_all[:days]
    return {
        "dates": keep_dates,
        "columns": {d: full["columns"][d] for d in keep_dates},
        "concept_count": full["concept_count"],
    }
