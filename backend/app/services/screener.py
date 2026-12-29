'Screener 服务(§6.3)'
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

import polars as pl

from app.datacore.repository import KlineRepository

logger = logging.getLogger(__name__)

# ── 自定义选股条件的安全解析(替代裸 SQL, 根除注入)────────────────
# 只接受 `列名 运算符 数值|列名` 三元组, 全部转成 Polars 表达式在内存过滤,
# 永不拼接/执行任何 SQL 字符串。列名必须真实存在于 enriched schema。
_COND_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|==|!=|=|>|<)\s*(.+?)\s*$")
_ORDER_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(asc|desc)?\s*$", re.IGNORECASE)
_OP_BUILDERS = {
    ">":  lambda c, v: c > v,
    ">=": lambda c, v: c >= v,
    "<":  lambda c, v: c < v,
    "<=": lambda c, v: c <= v,
    "==": lambda c, v: c == v,
    "!=": lambda c, v: c != v,
}
_MAX_CONDITIONS = 16


def _build_safe_filter(conditions: list[str], columns: set[str]) -> pl.Expr | None:
    '把 `列名 op 数值|列名` 条件串编译成 Polars 布尔表达式(AND)'
    if len(conditions) > _MAX_CONDITIONS:
        raise ValueError(f"条件过多(最多 {_MAX_CONDITIONS} 条)")
    parts: list[pl.Expr] = []
    for raw in conditions:
        if not isinstance(raw, str):
            raise ValueError(f"条件必须是字符串: {raw!r}")
        m = _COND_RE.match(raw)
        if not m:
            raise ValueError(f"非法条件(仅支持 `列 运算符 数值/列`): {raw!r}")
        left, op, rhs = m.group(1), m.group(2), m.group(3)
        if op == "=":
            op = "=="
        if left not in columns:
            raise ValueError(f"未知列: {left}")
        # 右值: 数字优先, 否则必须是真实列名
        try:
            right_expr: object = float(rhs)
        except ValueError:
            if rhs not in columns:
                raise ValueError(f"非法右值(应为数字或已知列): {rhs!r}") from None
            right_expr = pl.col(rhs)
        parts.append(_OP_BUILDERS[op](pl.col(left), right_expr))
    if not parts:
        return None
    combined = parts[0]
    for p in parts[1:]:
        combined = combined & p
    return combined


def _parse_safe_order(order_by: str, columns: set[str]) -> tuple[str, bool]:
    """解析 `列名 [asc|desc]` → (列名, descending)。非法抛 ValueError。"""
    m = _ORDER_RE.match(order_by)
    if not m or m.group(1) not in columns:
        raise ValueError(f"非法排序: {order_by!r}")
    return m.group(1), (m.group(2) or "asc").lower() == "desc"

# ── 进程级历史数据缓存 (避免 run_all 每次重新扫描 parquet + 计算指标) ──
_history_cache: dict[tuple[date, int], tuple[float, pl.DataFrame]] = {}
_HISTORY_CACHE_TTL = 120.0  # 秒


# 预设选股示例。经典信号策略由 StrategyEngine 同时用于选股和回测。
PRESET_STRATEGIES: dict[str, dict] = {
    "example_close_above_ma20": {
        "name": "收盘价高于 MA20 · 示例",
        "description": "筛选收盘价高于 20 日移动平均线的标的，按收盘价排列。",
        "filter": pl.col("close") > pl.col("ma20"),
        "order_by": "close",
        "descending": True,
    },
}


@dataclass
class ScreenerResult:
    as_of: date
    strategy: str | None
    rows: list[dict] = field(default_factory=list)
    total: int = 0
    elapsed_ms: float = 0.0


class ScreenerService:
    def __init__(self, repo: KlineRepository) -> None:
        self.repo = repo

    @staticmethod
    def clear_history_cache() -> None:
        """清空进程级 _history_cache (TTL 缓存)。

        清除数据后调用, 避免内存里的旧历史窗口残留导致策略/看板仍命中旧数据。
        """
        _history_cache.clear()

    def _load_enriched_for_date(self, target_date: date) -> pl.DataFrame:
        '从 enriched parquet 读取指定日期的基础数据并即时计算完整指标+信号'
        # 优先使用 repo 最新日缓存
        cache, cache_date = self.repo.get_enriched_latest()
        if cache is not None and not cache.is_empty() and cache_date == target_date:
            df = cache
            # JOIN instruments
            df_i = self.repo.get_instruments()
            if not df_i.is_empty():
                inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in df_i.columns]
                if "name" not in df.columns:
                    df = df.join(df_i.select(inst_cols), on="symbol", how="left")
            return df

        # 尝试从 repo 级预计算历史缓存中提取目标日期
        cached_hist = self.repo.get_enriched_history(target_date, 1)
        if cached_hist is not None and not cached_hist.is_empty() and "date" in cached_hist.columns:
            df = cached_hist.filter(pl.col("date") == target_date)
            if not df.is_empty():
                logger.debug("_load_enriched_for_date: repo history cache for %s", target_date)
                # JOIN instruments
                df_i = self.repo.get_instruments()
                if not df_i.is_empty():
                    inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in df_i.columns]
                    if "name" not in df.columns:
                        df = df.join(df_i.select(inst_cols), on="symbol", how="left")
                return df

        # 历史日期: 从 parquet 读取 14 列, 即时计算指标 (慢路径)
        enriched_dir = self.repo.store.data_dir / "kline_daily_enriched"
        ds = target_date.isoformat()
        target_parquet = enriched_dir / f"date={ds}" / "part.parquet"

        if not target_parquet.exists():
            return pl.DataFrame()

        try:
            df = pl.read_parquet(target_parquet)
        except Exception as e:
            logger.warning("load_enriched_for_date 失败: %s", e)
            return pl.DataFrame()

        if df.is_empty():
            return df

        # 即时计算指标: 需要加载历史窗口作 warmup
        df_full = self._compute_enriched_full(df, target_date)
        return df_full

    def _compute_enriched_full(self, df_target: pl.DataFrame, target_date: date) -> pl.DataFrame:
        """从 14 列基础数据即时计算完整 enriched (含全部指标和信号)。

        读取历史数据作为指标计算的 warmup, 计算完成后只返回目标日期的行。
        """
        from app.indicators.pipeline import (
            compute_indicators,
            compute_limit_signals,
            compute_signals,
        )

        # 加载 warmup 历史 (目标日期前 ~120 天)
        enriched_dir = self.repo.store.data_dir / "kline_daily_enriched"
        start = target_date - timedelta(days=150)
        read_cols = ["symbol", "date", "open", "high", "low", "close", "volume",
                     "amount", "raw_close", "raw_high", "raw_low"]

        try:
            lf = (
                pl.scan_parquet(str(enriched_dir / "**" / "*.parquet"))
                .filter(
                    (pl.col("date") >= start)
                    & (pl.col("date") <= target_date)
                )
                .sort(["symbol", "date"])
            )
            available = [c for c in read_cols if c in lf.schema]
            df_hist = lf.select(available).collect()
        except Exception as e:
            logger.warning("warmup 历史加载失败: %s", e)
            df_hist = df_target

        if df_hist.is_empty():
            df_hist = df_target

        # 计算指标
        df_full = compute_indicators(df_hist)
        df_full = compute_signals(df_full)

        # 计算涨跌停信号 (需要 instruments)
        instruments = self.repo.get_instruments()
        if instruments is not None and not instruments.is_empty():
            df_full = compute_limit_signals(df_full, instruments)

        # 只保留目标日期
        df_result = df_full.filter(pl.col("date") == target_date)

        # JOIN instruments (name, total_shares, float_shares)
        if not instruments.is_empty():
            inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in instruments.columns]
            if "name" not in df_result.columns:
                df_result = df_result.join(instruments.select(inst_cols), on="symbol", how="left")

        return df_result

    def _load_enriched_history(self, target_date: date, lookback_days: int) -> pl.DataFrame:
        '读取目标日期之前的基础行情数据, 供历史窗口策略使用'
        # 优先级 1: repo 级预计算缓存 (启动时 _refresh_enriched 已计算完整历史)
        t0 = time.perf_counter()
        cached = self.repo.get_enriched_history(target_date, lookback_days)
        if cached is not None and not cached.is_empty():
            # JOIN instruments (repo 缓存不含 name 等列)
            instruments = self.repo.get_instruments()
            if instruments is not None and not instruments.is_empty() and "name" not in cached.columns:
                inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"]
                             if c in instruments.columns]
                cached = cached.join(instruments.select(inst_cols), on="symbol", how="left")
            elapsed = (time.perf_counter() - t0) * 1000
            logger.info("_load_enriched_history(%s, %d): repo 缓存命中, %.1fms, %d 行",
                        target_date, lookback_days, elapsed, len(cached))
            return cached

        # 优先级 2: 进程级 history_cache (之前的 TTL 缓存)
        cache_key = (target_date, lookback_days)
        now = time.monotonic()
        ttl_cached = _history_cache.get(cache_key)
        if ttl_cached is not None:
            ts, cached_df = ttl_cached
            if now - ts < _HISTORY_CACHE_TTL:
                logger.debug("历史 TTL 缓存命中: %s lookback=%d", target_date, lookback_days)
                return cached_df
            del _history_cache[cache_key]

        # 优先级 3: scan_parquet + compute_indicators (慢路径, ~5s)
        logger.warning("_load_enriched_history 缓存未命中, 现算指标 (%s, %d)...",
                       target_date, lookback_days)
        from app.indicators.pipeline import (
            compute_indicators,
            compute_limit_signals,
            compute_signals,
        )

        warmup = 60
        start = target_date - timedelta(days=min((lookback_days + warmup) * 2, 180))

        enriched_dir = self.repo.store.data_dir / "kline_daily_enriched"
        read_cols = ["symbol", "date", "open", "high", "low", "close", "volume",
                     "amount", "raw_close", "raw_high", "raw_low"]

        try:
            lf = (
                pl.scan_parquet(str(enriched_dir / "**" / "*.parquet"))
                .filter((pl.col("date") >= start) & (pl.col("date") <= target_date))
                .sort(["symbol", "date"])
            )
            available = [c for c in read_cols if c in lf.collect_schema().names()]
            df_hist = lf.select(available).collect()
        except Exception as e:
            logger.warning("load_enriched_history 失败: %s", e)
            return pl.DataFrame()

        if df_hist.is_empty():
            return pl.DataFrame()

        df_full = compute_indicators(df_hist)
        df_full = compute_signals(df_full)

        instruments = self.repo.get_instruments()
        if instruments is not None and not instruments.is_empty():
            df_full = compute_limit_signals(df_full, instruments)

        if instruments is not None and not instruments.is_empty():
            inst_cols = [c for c in ["symbol", "name", "total_shares", "float_shares"] if c in instruments.columns]
            if "name" not in df_full.columns:
                df_full = df_full.join(instruments.select(inst_cols), on="symbol", how="left")

        # 裁剪掉 warmup 部分, 只保留 lookback 范围 (减少 group_by 开销)
        lookback_start = target_date - timedelta(days=lookback_days)
        if "date" in df_full.columns:
            df_full = df_full.filter(pl.col("date") >= lookback_start)

        df_full = df_full.sort(["symbol", "date"])

        elapsed = (time.perf_counter() - t0) * 1000
        logger.info("_load_enriched_history(%s, %d): computed in %.1fms, %d rows",
                    target_date, lookback_days, elapsed, len(df_full))

        _history_cache[cache_key] = (now, df_full)


        expired = [k for k, (ts, _) in _history_cache.items() if now - ts > _HISTORY_CACHE_TTL]
        for k in expired:
            del _history_cache[k]

        return df_full

    def run(
        self,
        as_of: date,
        conditions: list[str],
        order_by: str | None = None,
        limit: int = 30,
        pool: list[str] | None = None,
    ) -> ScreenerResult:
        """加载所需行情指标，按经校验的自定义表达式筛选。"""
        t0 = time.perf_counter()

        if not conditions:
            return ScreenerResult(as_of=as_of, strategy=None)

        # 从即时计算获取完整 enriched 数据
        df = self._load_enriched_for_date(as_of)
        if df.is_empty():
            return ScreenerResult(as_of=as_of, strategy=None)

        # Pool 过滤
        if pool:
            df = df.filter(pl.col("symbol").is_in(pool))

        # 安全过滤: 条件严格解析成 Polars 表达式在内存执行, 不再构造/执行任何 SQL,
        # 从根上消除自定义选股的 SQL 注入(列名校验 + 运算符白名单 + 数值/列右值)。
        cols = set(df.columns)
        try:
            flt = _build_safe_filter(conditions, cols)
            df_result = df.filter(flt) if flt is not None else df
            if order_by:
                order_col, descending = _parse_safe_order(order_by, cols)
                df_result = df_result.sort(order_col, descending=descending, nulls_last=True)
            if limit:
                df_result = df_result.head(int(limit))
        except ValueError as e:
            logger.warning("screener 条件非法, 拒绝: %s", e)
            raise
        except Exception as e:
            logger.warning("screener 过滤失败: %s", e)
            df_result = pl.DataFrame()

        rows = df_result.to_dicts() if not df_result.is_empty() else []
        elapsed = (time.perf_counter() - t0) * 1000

        return ScreenerResult(
            as_of=as_of,
            strategy=None,
            rows=rows,
            total=len(rows),
            elapsed_ms=elapsed,
        )

    def run_preset(
        self,
        strategy_id: str,
        as_of: date,
        pool: list[str] | None = None,
        precomputed: pl.DataFrame | None = None,
        basic_filter: dict | None = None,
        display_limit: int | None = None,
    ) -> ScreenerResult:
        '预设策略选股 — 从 enriched 读取预计算好的指标列后过滤'
        t0 = time.perf_counter()

        strat = PRESET_STRATEGIES.get(strategy_id)
        if not strat:
            raise ValueError(f"unknown strategy: {strategy_id}")

        if precomputed is not None and not precomputed.is_empty():
            df = precomputed
        else:
            df = self._load_enriched_for_date(as_of)
            if df.is_empty():
                return ScreenerResult(as_of=as_of, strategy=strategy_id)

        # 应用用户基础参数过滤（boards、价格区间等）
        if basic_filter and basic_filter.get("enabled", True):
            df = self._apply_basic_filter(df, basic_filter)

        # 应用策略过滤
        df = df.filter(strat["filter"])

        # 应用 pool
        if pool:
            df = df.filter(pl.col("symbol").is_in(pool))

        # 排序 + 限制
        order_col = strat["order_by"]
        if order_col in df.columns:
            df = df.sort(order_col, descending=strat.get("descending", True))

        # display_limit: None=不限制, 0=全部, N=前N个
        if display_limit == 0:
            limit = None  # 不限制
        elif display_limit is not None:
            limit = display_limit
        else:
            limit = None  # 未配置时默认不限制
        if limit is not None and limit > 0:
            df = df.head(limit)

        # 基于排序列生成 0-100 评分 (与 StrategyEngine 统一)
        if order_col in df.columns and not df.is_empty():
            col_vals = df[order_col].cast(pl.Float64)
            col_min = col_vals.min()
            col_max = col_vals.max()
            col_range = col_max - col_min
            if col_range and col_range > 0:
                normalized = (col_vals - col_min) / col_range
            else:
                normalized = pl.Series("norm", [0.5] * len(df))
            if not strat.get("descending", True):
                normalized = 1.0 - normalized
            df = df.with_columns((normalized * 100).alias("score"))

        rows = df.to_dicts()
        elapsed = (time.perf_counter() - t0) * 1000

        # sanitize
        for r in rows:
            for k, v in list(r.items()):
                if isinstance(v, float) and (v != v or abs(v) == float("inf")):
                    r[k] = None

        return ScreenerResult(
            as_of=as_of,
            strategy=strategy_id,
            rows=rows,
            total=len(rows),
            elapsed_ms=elapsed,
        )

    @staticmethod
    def _apply_basic_filter(df: pl.DataFrame, bf: dict) -> pl.DataFrame:
        """应用用户基础参数过滤（boards、价格区间、市值等）"""
        exprs: list[pl.Expr] = []
        if bf.get("price_min") is not None:
            exprs.append(pl.col("close") >= bf["price_min"])
        if bf.get("price_max") is not None:
            exprs.append(pl.col("close") <= bf["price_max"])
        if bf.get("float_cap_min") is not None and "float_shares" in df.columns:
            exprs.append(pl.col("close") * pl.col("float_shares") >= bf["float_cap_min"])
        if bf.get("float_cap_max") is not None and "float_shares" in df.columns:
            exprs.append(pl.col("close") * pl.col("float_shares") <= bf["float_cap_max"])
        if bf.get("amount_min") is not None:
            exprs.append(pl.col("amount") >= bf["amount_min"])
        if bf.get("amount_max") is not None:
            exprs.append(pl.col("amount") <= bf["amount_max"])
        if bf.get("turnover_min") is not None and "turnover_rate" in df.columns:
            exprs.append(pl.col("turnover_rate") >= bf["turnover_min"])
        if bf.get("turnover_max") is not None and "turnover_rate" in df.columns:
            exprs.append(pl.col("turnover_rate") <= bf["turnover_max"])
        if bf.get("exclude_st") and "name" in df.columns:
            exprs.append(~pl.col("name").str.contains("(?i)ST|\\*ST|退"))
        # 板块过滤
        boards = bf.get("boards")
        if boards and isinstance(boards, list) and len(boards) > 0:
            board_exprs: list[pl.Expr] = []
            for b in boards:
                if b == "沪主板":
                    board_exprs.append(pl.col("symbol").str.starts_with("60"))
                elif b == "深主板":
                    board_exprs.append(
                        pl.col("symbol").str.starts_with("00")
                        | pl.col("symbol").str.starts_with("001")
                    )
                elif b == "创业板":
                    board_exprs.append(
                        pl.col("symbol").str.starts_with("300")
                        | pl.col("symbol").str.starts_with("301")
                    )
                elif b == "科创板":
                    board_exprs.append(pl.col("symbol").str.starts_with("688"))
                elif b == "北交所":
                    board_exprs.append(pl.col("symbol").str.contains(r"\.BJ$"))
            if board_exprs:
                exprs.append(pl.any_horizontal(board_exprs))
        if exprs:
            return df.filter(pl.all_horizontal(exprs))
        return df

    def latest_date(self) -> date | None:
        d = self.repo.enriched_latest_date()
        if d:
            return d
        # 回退 DuckDB
        try:
            res = self.repo.execute_one(
                "SELECT max(date) FROM kline_enriched",
            )
            if res and res[0]:
                d = res[0]
                return d if isinstance(d, date) else date.fromisoformat(str(d))
        except Exception:
            return None
        return None
