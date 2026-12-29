"""选择均线等日线看板指标所需的上一份完整交易日数据。"""
from __future__ import annotations

import logging
from datetime import date

logger = logging.getLogger(__name__)

MIN_FULL_MARKET_ROWS = 3000     # A 股约 5000+ 只; 低于此视为稀疏/残缺
MIN_INDICATOR_COVERAGE = 0.8    # 均线列非空占比下限
INDICATOR_COLS = ("ma5", "ma20", "ma60")
MAX_CANDIDATES = 4


def _check(df) -> str:
    """返回空串表示合格, 否则返回不合格原因。"""
    if df is None or df.is_empty():
        return "0 行"
    if df.height < MIN_FULL_MARKET_ROWS:
        return f"仅 {df.height} 行(<{MIN_FULL_MARKET_ROWS}, 稀疏)"
    for col in INDICATOR_COLS:
        if col not in df.columns:
            return f"缺 {col} 列"
        cov = 1 - df[col].null_count() / df.height
        if cov < MIN_INDICATOR_COVERAGE:
            return f"{col} 非空率 {cov * 100:.0f}%<{MIN_INDICATOR_COVERAGE * 100:.0f}%"
    return ""


def pick_prev_complete_day(svc, data_dir, as_of: date, expected_prev: date | None) -> dict:
    """返回 {df, day, status, reason, tried}。df 在 unavailable 时为 None。"""
    tried: list[dict] = []
    try:
        dirs = sorted(p.name[5:] for p in (data_dir / "kline_daily_enriched").glob("date=*"))
    except Exception as e:
        logger.warning("日线因子: 扫描 enriched 目录失败: %s", e)
        dirs = []
    cands = [d for d in dirs if d < as_of.isoformat()][-MAX_CANDIDATES:][::-1]
    for ds in cands:
        try:
            df = svc._load_enriched_for_date(date.fromisoformat(ds))
        except Exception as e:
            logger.warning("日线因子: 加载 %s 的 enriched 失败: %s", ds, e)
            tried.append({"day": ds, "reason": f"加载失败: {str(e)[:80]}"})
            continue
        bad = _check(df)
        if bad:
            logger.warning("日线因子: %s 的 enriched 不合格(%s), 尝试更早一天", ds, bad)
            tried.append({"day": ds, "reason": bad})
            continue
        day = date.fromisoformat(ds)
        if expected_prev is None or day == expected_prev:
            return {"df": df, "day": ds, "status": "ok", "reason": "", "tried": tried}
        return {"df": df, "day": ds, "status": "stale",
                "reason": f"上一交易日 {expected_prev} 数据不完整, 改用 {ds}", "tried": tried}
    reason = "; ".join(f"{t['day']}: {t['reason']}" for t in tried) or "没有早于今天的 enriched 目录"
    logger.warning("日线因子: 没有合格的上一交易日数据(%s)", reason)
    return {"df": None, "day": None, "status": "unavailable", "reason": reason, "tried": tried}
