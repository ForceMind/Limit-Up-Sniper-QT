from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class PriceLookupError(RuntimeError):
    """最新收盘价的查询本身失败(库故障等), 不是"某只票没有日K"。"""


def _last_close_rows(repo, codes: list[str]) -> list:
    """宽松版与严格版共用的唯一一条 SQL。取每只票**最新一行**, 不限日期(停牌票会拿到旧收盘价)。"""
    ph = ",".join("?" * len(codes))   # 参数化(不拼接字符串)
    return repo.execute_all(
        f"""SELECT symbol, close FROM (
              SELECT symbol, close,
                     ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
              FROM kline_daily WHERE symbol IN ({ph})
            ) WHERE rn = 1""", list(codes)
    )


def last_close_prices(repo, codes: list[str]) -> dict[str, float]:
    '{code: 最新收盘价}'
    if not codes:
        return {}
    try:
        return {r[0]: float(r[1]) for r in _last_close_rows(repo, codes)}
    except Exception as e:
        logger.warning("last_close_prices 查询失败(按无价处理): %s", e)
        return {}


def last_close_prices_strict(repo, codes: list[str]) -> dict[str, float]:
    """同 `last_close_prices`, 但查询失败抛 `PriceLookupError`, 不把故障伪装成"没有价格"。

    close 为空的行按"该票无价"处理(数据边界, 由调用方列出), 不当作查询失败。
    """
    if not codes:
        return {}
    try:
        rows = _last_close_rows(repo, codes)
    except Exception as e:
        raise PriceLookupError(f"最新收盘价查询失败: {str(e)[:200]}") from e
    return {r[0]: float(r[1]) for r in rows if r[1] is not None}


def fetch_run_prices(last_prices_fn, codes, data_dir) -> tuple[dict[str, float], dict]:
    '上架模型整轮运行(`model_runner.run_all_listed`)的统一取价点'
    codes = sorted(codes)
    if not codes:
        return {}, {}
    try:
        prices = last_prices_fn(codes) or {}
    except Exception as e:
        why = f"取价失败: {str(e)[:200]}"
        from app.services import ops_notify
        ops_notify.alarm("model_run", "取价失败, 模型运行已中止",
                         f"{why}。本轮没有运行任何上架模型、没有下单、没有写运行标记, "
                         "持仓的到期卖出与止损都未执行", data_dir=data_dir)
        return {}, {"aborted": why}
    missing = [c for c in codes if not prices.get(c) or prices[c] <= 0]
    if missing:
        logger.warning("上架模型运行: %d 只持仓代码查不到日K收盘价, 本轮无法到期卖出/止损: %s",
                       len(missing), ",".join(missing))
        return prices, {"missing_price": missing}
    return prices, {}


def prev_closes_by_data_dir(data_dir, codes: list[str], before: str) -> dict[str, float]:
    '{code: `before` 之前最后一个交易日的收盘价}'
    return _query_prev_closes(data_dir, codes, before)[0]


def _query_prev_closes(data_dir, codes: list[str], before: str) -> tuple[dict[str, float], str]:
    '内部: 同上, 但**把失败暴露出来**'
    if not codes:
        return {}, ""
    from pathlib import Path
    d = Path(data_dir).as_posix()
    ph = ",".join("?" * len(codes))
    try:
        import duckdb
        con = duckdb.connect(":memory:")
        try:
            rows = con.execute(
                f"""SELECT symbol, close FROM (
                      SELECT symbol, close,
                             ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn
                      FROM read_parquet('{d}/kline_daily/**/*.parquet', union_by_name=true)
                      WHERE symbol IN ({ph}) AND CAST(date AS VARCHAR) < ?
                    ) WHERE rn = 1""", [*codes, before]
            ).fetchall()
        finally:
            con.close()
        return {r[0]: float(r[1]) for r in rows if r[1] is not None}, ""
    except Exception as e:
        # warning 而非 debug: 这是故障不是常态, 静默下去就是涨停闸悄悄失效。
        logger.warning("prev_closes_by_data_dir 查询失败(涨停闸将失去日线源): %s", e)
        return {}, str(e)[:200]


def resolve_prev_close(data_dir, code: str, as_of: str, *,
                       hint: float | None = None) -> tuple[float, str]:
    '涨停闸用的前收 + **来源标记**'
    vals, err = _query_prev_closes(data_dir, [code], as_of)
    v = float(vals.get(code) or 0.0)
    if v > 0:
        return v, "daily"
    _why = f"查询失败: {err}" if err else "无该标的"
    if hint and hint > 0:
        logger.warning("前收回退分钟K: %s as_of=%s (日线%s)", code, as_of, _why)
        return float(hint), "minute_hint"
    logger.warning("前收两源皆无, 涨停闸无判据: %s as_of=%s (日线%s)", code, as_of, _why)
    return 0.0, "error" if err else "missing"
