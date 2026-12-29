"""Market bar archive integrity checks and backfill utilities."""
from __future__ import annotations

import logging
import statistics
import time
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

ARCHIVE_MIN_COVERAGE = 0.8
ARCHIVE_MIN_SIZE_RATIO = 0.5
MIN_ARCHIVES_FOR_SIZE_CHECK = 4
RETRY_ROUNDS = 3
RETRY_WAIT_S = 35.0
TODAY_RETRY_BUDGET_S = 2 * RETRY_ROUNDS * RETRY_WAIT_S
ARCHIVE_WAIT_BUDGET_S = 90 * 60.0
_ARCHIVE_STATUS_CN = {"refused": "拒绝归档", "no_today_file": "当日文件不存在"}
COVERAGE_REF_N = 10
COVERAGE_LOW_RATIO = 0.99
RECONCILE_DAYS = 10


def archive_path(bdir: Path, day: date) -> Path:
    return Path(bdir) / f"bars_{day.isoformat().replace('-', '')}.parquet"


def anomalous_archives(bdir: Path) -> list[Path]:
    files = sorted(Path(bdir).glob("bars_*.parquet"))
    if len(files) < MIN_ARCHIVES_FOR_SIZE_CHECK:
        return []
    sizes = {p: p.stat().st_size for p in files}
    med = statistics.median(sizes.values())
    return [p for p, s in sizes.items() if s < med * ARCHIVE_MIN_SIZE_RATIO]


def recent_trading_days(need: int, is_trading_day, today: date | None = None) -> list[date]:
    out: list[date] = []
    d = (today or datetime.now().date()) - timedelta(days=1)
    for _ in range(20):
        if len(out) >= need:
            break
        if is_trading_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out


def missing_days(bdir: Path, need: int, is_trading_day, today: date | None = None) -> list[date]:
    have = {p.stem[5:] for p in Path(bdir).glob("bars_*.parquet")}
    bad = {p.stem[5:] for p in anomalous_archives(bdir)}
    keys = {d: d.isoformat().replace("-", "") for d in recent_trading_days(need, is_trading_day, today)}
    return [d for d, k in keys.items() if k not in have or k in bad]

_SYMBOL_COUNT_CACHE: dict[tuple, int] = {}


def archive_symbol_count(p: Path) -> int:
    import polars as pl
    st = Path(p).stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    if key not in _SYMBOL_COUNT_CACHE:
        n = pl.scan_parquet(p).select(pl.col("symbol").n_unique()).collect().item()
        if len(_SYMBOL_COUNT_CACHE) > 500:
            _SYMBOL_COUNT_CACHE.clear()
        _SYMBOL_COUNT_CACHE[key] = int(n)
    return _SYMBOL_COUNT_CACHE[key]


def low_coverage_days(bdir: Path, days: list[date], *, ref_n: int = COVERAGE_REF_N,
                      ratio: float = COVERAGE_LOW_RATIO) -> dict:
    files = sorted(Path(bdir).glob("bars_*.parquet"))
    counts: dict[str, int] = {}
    errors: dict[str, str] = {}
    want = {d.isoformat().replace("-", "") for d in days}
    for p in files[-ref_n:] + [p for p in files[:-ref_n] if p.stem[5:] in want]:
        try:
            counts[p.stem[5:]] = archive_symbol_count(p)
        except Exception as e:
            errors[p.stem[5:]] = f"{type(e).__name__}: {str(e)[:80]}"
    ref_pool = [counts[p.stem[5:]] for p in files[-ref_n:] if p.stem[5:] in counts]
    ref = max(ref_pool) if ref_pool else None
    low, unknown = [], []
    for d in sorted(days):
        k = d.isoformat().replace("-", "")
        if k in errors:
            unknown.append({"day": d.isoformat(), "error": errors[k]})
        elif k in counts and ref and counts[k] < ref * ratio:
            low.append({"day": d.isoformat(), "symbols": counts[k], "ref": ref})
    return {"low": low, "unknown": unknown, "ref": ref}


def archive_symbol_pool(repo) -> tuple[list[str], str]:
    from app.services.daily_sync_guard import live_only
    rows = repo.execute_all(
        "SELECT DISTINCT symbol FROM (SELECT symbol, date, ROW_NUMBER() OVER "
        "(PARTITION BY symbol ORDER BY date DESC) rn FROM kline_daily) WHERE rn=1"
    )
    pool = sorted({r[0] for r in rows})
    try:
        inst = repo.get_instruments()
        dim_ok = inst is not None and not inst.is_empty() and "symbol" in inst.columns
    except Exception:
        dim_ok = False
    live = live_only(pool, repo)
    if not dim_ok:
        note = f"在市维表读不到或为空, 未剔除退市码(沿用原池{len(pool)}只)"
        logger.warning("5分钟K标的池: %s", note)
    else:
        note = f"已剔除不在在市维表的代码{len(pool) - len(live)}只(余{len(live)}只)"
    return live, note


def fetch_symbols(provider, symbols: list[str], start: datetime, end: datetime, chunk_size: int, *,
                  sleep=None, progress=None, label: str = "", log_prefix: str = "barnn backfill",
                  min_coverage: float | None = None, retry_budget_s: float | None = None,
                  clock=time.monotonic):
    import polars as pl
    sleep = sleep or time.sleep
    parts: list = []
    got: set = set()
    pending = list(symbols)
    t_first = None
    for rnd in range(RETRY_ROUNDS + 1):
        if rnd:
            if min_coverage is not None and len(got) / max(1, len(symbols)) >= min_coverage:
                break
            if retry_budget_s is not None and clock() - t_first + RETRY_WAIT_S > retry_budget_s:
                logger.warning("%s %s 重试已用%.0fs, 超出上限%.0fs, 停止重试(%d 只仍失败)",
                               log_prefix, label, clock() - t_first, retry_budget_s, len(pending))
                break
            logger.warning("%s %s 第%d轮重试: %d 只失败, 等%.0fs", log_prefix, label, rnd, len(pending), RETRY_WAIT_S)
            sleep(RETRY_WAIT_S)
            from app.data_providers.breaker_patience import reset_giveup
            reset_giveup()
        failed: list[str] = []
        for i in range(0, len(pending), chunk_size):
            chunk = pending[i:i + chunk_size]
            if progress:
                progress(f"{label} 第{rnd + 1}轮 批次{i // chunk_size + 1}/{(len(pending) - 1) // chunk_size + 1}")
            try:
                df = provider.get_minute(chunk, start, end, "stock", freq="5m")
            except Exception as e:
                logger.warning("%s %s 批次失败(%d只): %s", log_prefix, label, len(chunk), str(e)[:80])
                failed.extend(chunk)
                continue
            if df is not None and not df.is_empty():
                parts.append(df)
                if min_coverage is not None:
                    got.update(df["symbol"].unique().to_list())
            failed.extend(getattr(provider, "last_failed_minute_symbols", None) or [])
        if t_first is None:
            t_first = clock()
        if not failed:
            pending = []
            break
        pending = failed
    big = pl.concat(parts, how="vertical_relaxed") if parts else None
    return big, len(pending)


def fetch_day(provider, symbols: list[str], day: date, chunk_size: int, *,
              sleep=time.sleep, progress=None):
    start = datetime.combine(day, datetime.min.time()).replace(hour=9)
    end = datetime.combine(day, datetime.min.time()).replace(hour=15, minute=1)
    return fetch_symbols(provider, symbols, start, end, chunk_size, sleep=sleep, progress=progress,
                         label=str(day))


def backfill_days(bdir: Path, provider, symbols: list[str], days: list[date], chunk_size: int, *,
                  sleep=time.sleep, progress=None, deadline: float | None = None,
                  clock=time.monotonic) -> dict[str, str]:
    results: dict[str, str] = {}
    for day in days:
        if deadline is not None and clock() >= deadline:
            results[day.isoformat()] = "超出本次回补时限, 未拉取(下次对账再补)"
            continue
        big, still_failed = fetch_day(provider, symbols, day, chunk_size, sleep=sleep, progress=progress)
        if big is None:
            results[day.isoformat()] = f"无数据(失败{still_failed}只), 跳过"
            logger.warning("barnn backfill %s 无数据(失败%d只), 跳过该日", day, still_failed)
            continue
        got_day = str(big["datetime"].max())[:10]
        if got_day != day.isoformat():
            results[day.isoformat()] = f"返回数据日期={got_day}, 拒绝落盘"
            logger.warning("barnn backfill %s 返回数据日期=%s, 拒绝落盘", day, got_day)
            continue
        cov = big["symbol"].n_unique() / max(1, len(symbols))
        if cov < ARCHIVE_MIN_COVERAGE:
            results[day.isoformat()] = f"覆盖率{cov * 100:.0f}%<{ARCHIVE_MIN_COVERAGE * 100:.0f}%(失败{still_failed}只), 拒绝落盘"
            logger.warning("barnn backfill %s 覆盖率%.0f%%<%.0f%%(失败%d只), 拒绝落盘",
                           day, cov * 100, ARCHIVE_MIN_COVERAGE * 100, still_failed)
            continue
        dst = archive_path(bdir, day)
        new_n, old_note = big["symbol"].n_unique(), ""
        if dst.exists():
            try:
                old_n = archive_symbol_count(dst)
            except Exception as e:
                old_n, old_note = None, f", 原文件读不出标的数({type(e).__name__})已替换"
            if old_n is not None and new_n <= old_n:
                results[day.isoformat()] = f"未改善(新{new_n}只≤原{old_n}只), 保留原文件"
                logger.warning("barnn backfill %s 新结果%d只≤原文件%d只, 保留原文件", day, new_n, old_n)
                continue
            if old_n is not None:
                old_note = f", 原文件{old_n}只已替换"
        tmp = dst.with_suffix(".parquet.tmp")
        big.write_parquet(tmp)
        tmp.replace(dst)
        results[day.isoformat()] = (f"已归档 {big.height} 行{new_n}只, 覆盖{cov * 100:.0f}%"
                                    f"(失败{still_failed}只){old_note}")
        logger.info("barnn backfill %s 归档: %d 行, 覆盖%.0f%%(失败%d只)", day, big.height, cov * 100, still_failed)
    return results


def quarantine_anomalous(bdir: Path, *, confirm: bool, now: datetime | None = None) -> dict:
    bad = anomalous_archives(bdir)
    out = {"anomalous": [{"file": p.name, "bytes": p.stat().st_size} for p in bad], "quarantined": []}
    if confirm:
        stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
        for p in bad:
            dst = p.with_name(f"{p.name}.bad-{stamp}")
            p.rename(dst)
            out["quarantined"].append(dst.name)
    return out


def fetch_today_until_ready(start_fn, status_fn, *, state_fn=None, max_attempts: int = 3,
                            poll_s: float = 60.0, budget_s: float = ARCHIVE_WAIT_BUDGET_S,
                            gap_s: float = 60.0, sleep=None, clock=time.monotonic) -> tuple[bool, str]:
    sleep = sleep or time.sleep
    t0, reason = clock(), ""
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            if clock() - t0 + gap_s >= budget_s:
                break
            logger.warning("barnn 归档: %s, %.0fs 后第%d次重发拉取", reason, gap_s, attempt)
            sleep(gap_s)
        start_fn()
        while clock() - t0 < budget_s:
            sleep(poll_s)
            fresh = status_fn() or {}
            if fresh.get("status") == "ok":
                return True, ""
            st = (state_fn() if state_fn else None) or {}
            if fresh.get("status") == "stale_failed_fetch" or (st.get("status") == "failed" and not st.get("running")):
                reason = f"第{attempt}次拉取失败: {fresh.get('fetch_error') or st.get('error') or '原因未记录'}"
                break
        else:
            return False, f"{reason + '; ' if reason else ''}等待{budget_s / 60:.0f}分钟仍未就绪"
    return False, reason


def archive_today(start_fn, data_dir, *, sleep=None, clock=time.monotonic, **wait_kw) -> dict:
    from app.services import bar_nn_live, ops_notify
    from app.services.bar_nn_server import archive_today_bars
    ok, why = fetch_today_until_ready(start_fn, lambda: bar_nn_live.today_min5_freshness(data_dir),
                                      state_fn=bar_nn_live.fetch_state, sleep=sleep, clock=clock, **wait_kw)
    if not ok:
        ops_notify.alarm("barnn_archive", "5分钟K归档失败: 今日归档缺失", why, data_dir=data_dir)
        return {"status": "fetch_failed", "note": why}
    res = archive_today_bars(data_dir)
    if res.get("status") != "ok":
        st = res.get("status")
        ops_notify.alarm("barnn_archive", "5分钟K归档未完成",
                         f"{_ARCHIVE_STATUS_CN.get(st, '归档异常')}: {res.get('note', '')}", data_dir=data_dir)
    return res
