'日K批量同步的失败处置: 失败重试 + 退市代码不算失败'

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

RETRY_ROUNDS = 3
RETRY_WAIT_S = 60.0
BULK_MIN_SYMBOLS = 50  # 少于此数视为单只/小批手动调用, 一律严格(不重试、不忽略)
MAX_TOLERATED_FAIL_FRAC = (
    0.01  # 在市标的重试后仍失败 ≤ max(10, 1%) 视为偶发缺口: 落盘后继续, 记入缺口表待补
)
MAX_GAP_ATTEMPTS = (
    5  # 缺口标的补拉累计失败这么多次后不再自动重试(仍留在表里, 体检持续报告, 需人工处理)
)
GAP_FILE = "daily_sync_gaps.json"


def fetch_chunk(provider, chunk, start, end, asset_type):
    """拉一批日K, 返回 (df|None, 该批失败标的)。批整体抛异常 → 整批算失败。"""
    try:
        df = provider.get_daily(chunk, start, end, asset_type)
    except Exception as e:
        logger.warning("行情源拉取日K失败(%d 只): %s", len(chunk), e)
        return None, list(chunk)
    return df, list(getattr(provider, "last_failed_symbols", None) or [])


def retry_failed(
    provider,
    failed,
    start,
    end,
    asset_type,
    chunk_size,
    *,
    rounds=RETRY_ROUNDS,
    wait=None,
    sleep=None,
):
    """重试失败标的, 返回 (补拉到的 DataFrame 列表, 仍失败的标的)。"""
    wait = RETRY_WAIT_S if wait is None else wait
    got: list = []
    pending = list(failed)
    for rnd in range(1, rounds + 1):
        if not pending:
            break
        logger.warning("日K第%d轮重试: %d 只失败, 等 %.0fs", rnd, len(pending), wait)
        (sleep or time.sleep)(wait)
        from app.data_providers.breaker_patience import reset_giveup

        reset_giveup()  # 放弃窗口(300s)长于这里的等待, 不清掉的话本轮重试会瞬间全部失败
        nxt: list[str] = []
        for i in range(0, len(pending), chunk_size):
            df, bad = fetch_chunk(provider, pending[i : i + chunk_size], start, end, asset_type)
            if df is not None and not df.is_empty():
                got.append(df)
            nxt.extend(bad)
        pending = nxt
    return got, pending


def split_inactive(failed, known_inactive):
    """把失败标的分成 (真失败, 疑似退市/无数据)。"""
    inactive = [s for s in failed if s in known_inactive]
    real = [s for s in failed if s not in known_inactive]
    if inactive:
        logger.info(
            "日K: %d 只不在在市维表且无数据(疑似退市), 已忽略: %s%s",
            len(inactive),
            ", ".join(inactive[:10]),
            " …" if len(inactive) > 10 else "",
        )
    return real, inactive


def live_only(symbols, repo) -> list[str]:
    """剔除不在在市维表的代码(退市/未上市)。必盈对它们回 HTTP 503(不是 404), 连续失败会打开熔断器连带短路邻近标的。
    维表读不到/为空时原样返回(宁可严格, 不乱剔除)。"""
    inactive = inactive_symbols(symbols, repo)
    return [s for s in symbols if s not in inactive] if inactive else list(symbols)


def inactive_symbols(symbols, repo) -> set[str]:
    """标的池里不在在市维表的代码。维表读不到/为空时返回空集(宁可严格, 不乱忽略)。"""
    try:
        inst = repo.get_instruments()
        if inst is None or inst.is_empty() or "symbol" not in inst.columns:
            return set()
        live = set(inst["symbol"].to_list())
    except Exception as e:
        logger.warning("读取在市维表失败, 不忽略任何失败标的: %s", e)
        return set()
    return {s for s in symbols if s not in live}


# ---------------------------------------------------------------------------
# 缺口表: 被容忍的在市缺口不能只记日志 —— 增量同步起点是全局最新日, 这些标的缺的那天永远不会再被请求
# ---------------------------------------------------------------------------


def _gap_path(data_dir) -> Path:
    return Path(data_dir) / GAP_FILE


def load_gaps(data_dir) -> dict[str, dict]:
    """{symbol: {"since": "YYYY-MM-DD", "attempts": n}}; 文件不存在=没有缺口; 损坏时如实报警并按空处理。"""
    try:
        return json.loads(_gap_path(data_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("读取日K缺口表失败(按空处理, 缺口可能暂时不被补拉): %s", e)
        return {}


def _save_gaps(data_dir, gaps: dict) -> None:
    p = _gap_path(data_dir)
    if not gaps:
        p.unlink(missing_ok=True)
        return
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".gaps_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(gaps, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def record_gaps(data_dir, symbols, since) -> None:
    """记录本次被容忍的缺口。同一标的保留最早的缺失起点与已有的重试计数。写失败只记日志, 不影响同步。"""
    try:
        gaps = load_gaps(data_dir)
        for s in symbols:
            old = gaps.get(s)
            first = min(old["since"], since.isoformat()) if old else since.isoformat()
            gaps[s] = {"since": first, "attempts": old["attempts"] if old else 0}
        _save_gaps(data_dir, gaps)
    except Exception as e:
        logger.warning("日K缺口表写入失败(本次缺口不会被自动补拉): %s", e)


def no_history(repo, symbols) -> set[str]:
    """这些代码里, 本地 kline_daily 从没有过任何一行的(新股上市前必盈日K接口对它们回 503)。读失败返回空集(宁可当失败处理, 不乱忽略)。"""
    symbols = list(symbols)
    have: set[str] = set()
    try:
        for i in range(0, len(symbols), 400):
            chunk = symbols[i : i + 400]
            marks = ",".join("?" * len(chunk))
            rows = repo.execute_all(
                f"SELECT DISTINCT symbol FROM kline_daily WHERE symbol IN ({marks})", chunk
            )
            have.update(str(r[0]) for r in rows)
    except Exception as e:
        logger.warning('查询标的是否有日K历史失败, 不做"未上市"判断: %s', e)
        return set()
    return {s for s in symbols if s not in have}


def note_pending(repo, symbols) -> set[str]:
    """批量日K同步里失败的代码中, 找出疑似未上市的(本地无历史), 记下来并返回。"""
    pending = no_history(repo, symbols)
    record_pending(repo.store.data_dir, pending)
    return pending


PENDING_FILE = "daily_pending_listing.json"
PENDING_SHOW_DAYS = 3  # 体检只展示最近这几天还在出现的


def record_pending(data_dir, symbols, *, today: date | None = None) -> None:
    """记录"疑似未上市"的代码(日K接口回 503 且本地无任何历史): 保留首次出现日期, 更新最近出现日期。写失败只记日志。"""
    if not symbols:
        return
    try:
        p = Path(data_dir) / PENDING_FILE
        try:
            cur = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            cur = {}
        day = (today or date.today()).isoformat()
        for s in symbols:
            cur[s] = {"first": cur.get(s, {}).get("first", day), "last": day}
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".pend_", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception as e:
        logger.warning("疑似未上市记录写入失败: %s", e)


def load_pending(data_dir, *, today: date | None = None) -> dict[str, dict]:
    try:
        cur = json.loads((Path(data_dir) / PENDING_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    cutoff = ((today or date.today()) - timedelta(days=PENDING_SHOW_DAYS)).isoformat()
    return {s: v for s, v in cur.items() if v.get("last", "") >= cutoff}


def heal_gaps(
    repo, provider, chunk_size, end, *, asset_type="stock", today: date | None = None
) -> dict:
    '补拉缺口表里的标的'
    out = {"healed": 0, "still_failed": 0, "rows": 0, "skipped": 0}
    try:
        data_dir = repo.store.data_dir
        gaps = load_gaps(data_dir)
        day = (today or date.today()).isoformat()

        todo = [
            s
            for s, g in gaps.items()
            if g.get("attempts", 0) < MAX_GAP_ATTEMPTS or g.get("last") != day
        ]
        out["skipped"] = len(gaps) - len(todo)
        if not todo:
            return out
        start = min(datetime.fromisoformat(gaps[s]["since"]) for s in todo)
        failed: list[str] = []
        frames = []
        for i in range(0, len(todo), chunk_size):
            df, bad = fetch_chunk(provider, todo[i : i + chunk_size], start, end, asset_type)
            if df is not None and not df.is_empty():
                frames.append(df)
            failed.extend(bad)
        if frames:
            import polars as pl

            merged = pl.concat(frames, how="diagonal_relaxed")
            repo.append_daily(merged)
            out["rows"] = merged.height
        bad_set = set(failed)
        pending = (
            no_history(repo, bad_set) if bad_set else set()
        )  # 本地从没有过日K行 → 疑似未上市, 不留在缺口表里
        for s in todo:
            if s in pending:
                gaps.pop(s)
                logger.info("日K缺口标的 %s 无任何历史且接口仍失败, 视为尚未上市, 移出缺口表", s)
            elif s in bad_set:
                gaps[s]["attempts"] = gaps[s].get("attempts", 0) + 1
                gaps[s]["last"] = day
                if gaps[s]["attempts"] == MAX_GAP_ATTEMPTS:
                    logger.error(
                        "日K缺口标的 %s 补拉累计失败 %d 次, 此后每天只重试一次(缺失起点 %s)",
                        s,
                        MAX_GAP_ATTEMPTS,
                        gaps[s]["since"],
                    )
            else:
                gaps.pop(s)
        record_pending(data_dir, pending, today=today)
        _save_gaps(data_dir, gaps)
        out["healed"] = len(todo) - len(bad_set)
        out["still_failed"] = len(bad_set - pending)
        logger.warning(
            "日K缺口补拉: 补上 %d 只(%d 行), 仍失败 %d 只, 已放弃 %d 只",
            out["healed"],
            out["rows"],
            out["still_failed"],
            out["skipped"],
        )
    except Exception as e:
        logger.warning("日K缺口补拉异常(不影响主同步): %s", e)
    return out


# ---------------------------------------------------------------------------
# 当天日K完整性判定 / 增量起点自愈 / 有限次重试
# ---------------------------------------------------------------------------

READY_MIN_COVERAGE = 0.8  # 当天行数 ≥ 近期满额的此比例才算发布完整(与体检同口径)
READY_WINDOW_DAYS = 12


class DailyNotReady(RuntimeError):
    """当天日K还没发布完整: 不能据此算 enriched / 结算 / 估值。"""


def daily_counts(repo, n: int = READY_WINDOW_DAYS) -> dict[str, int]:
    rows = repo.execute_all(
        f"SELECT date, COUNT(*) FROM kline_daily GROUP BY date ORDER BY date DESC LIMIT {int(n)}"
    )
    return {str(r[0])[:10]: int(r[1]) for r in rows}


def day_ready(repo, day: date) -> tuple[bool, int, int]:
    """(是否完整, 当天行数, 参照满额行数)。参照 = 窗口内**其他**日子的最大行数; 没有历史参照(首次拉取)不拦。"""
    counts = daily_counts(repo)
    ds = day.isoformat()
    ref = max((v for k, v in counts.items() if k != ds), default=0)
    rows = counts.get(ds, 0)
    if ref == 0:
        return True, rows, ref
    return rows >= ref * READY_MIN_COVERAGE, rows, ref


def ensure_day_ready(repo, day: date) -> None:
    ok, rows, ref = day_ready(repo, day)
    if not ok:
        raise DailyNotReady(
            f"{day} 的日K仅 {rows} 行(近期满额约 {ref}, 低于 {int(READY_MIN_COVERAGE * 100)}%): "
            "数据源尚未发布完整, 本次不计算 enriched, 稍后重试"
        )


def latest_complete_day(repo) -> date | None:
    counts = daily_counts(repo)
    if not counts:
        return None
    ref = max(counts.values())
    full = [k for k, v in counts.items() if v >= ref * READY_MIN_COVERAGE]
    return date.fromisoformat(max(full)) if full else None


def heal_start(repo, latest_daily: date) -> date:
    """增量同步的起点: 最新**完整**日与最新有数据日取较早者, 残缺的日子会被重拉。读失败退回 latest_daily。"""
    try:
        done = latest_complete_day(repo)
    except Exception as e:
        logger.warning("读取最新完整日失败, 增量起点退回最新有数据日: %s", e)
        return latest_daily
    return min(latest_daily, done) if done else latest_daily


def schedule_retry(
    scheduler,
    fn,
    job_id: str,
    tries: dict,
    day_key: str,
    *,
    max_tries: int,
    delay_min: int,
    now: datetime | None = None,
) -> bool:
    """一次性重试任务(同 job_id 替换)。每个 day_key 最多 max_tries 次; 超限返回 False, 由调用方如实报错。"""
    n = tries.get(day_key, 0)
    if n >= max_tries:
        return False
    tries[day_key] = n + 1
    from apscheduler.triggers.date import DateTrigger

    run_at = (now or datetime.now().astimezone()) + timedelta(minutes=delay_min)
    scheduler.add_job(
        fn,
        trigger=DateTrigger(run_date=run_at),
        id=job_id,
        misfire_grace_time=3600,
        replace_existing=True,
    )
    return True


def ready_or_retry(
    scheduler,
    repo,
    fn,
    job_id: str,
    tries: dict,
    *,
    max_tries: int,
    delay_min: int,
    today: date | None = None,
) -> bool:
    '当天日K已完整(或今天不是交易日)返回 True; 否则登记有限次重试并返回 False'
    from app.services import ops_notify
    from app.services.trade_calendar import is_trading_day

    today = today or date.today()
    if not is_trading_day(today, data_dir=repo.store.data_dir):
        return True
    try:
        ok, rows, ref = day_ready(repo, today)
        why = f"当天日K仅 {rows} 行(满额约 {ref})"
    except Exception as e:
        ok, why = False, f"日K就绪检查失败: {str(e)[:200]}"
        ops_notify.alarm(
            "day_not_ready", f"日K就绪检查失败, 作业推迟: {job_id}", why, data_dir=repo.store.data_dir
        )
    if ok:
        return True
    if schedule_retry(
        scheduler, fn, job_id, tries, f"{job_id}:{today}", max_tries=max_tries, delay_min=delay_min
    ):
        logger.warning("%s: %s, %d 分钟后重试", job_id, why, delay_min)
    else:
        logger.error("%s: %s, 已达重试上限 %d 次, 今天不再自动重试", job_id, why, max_tries)
        ops_notify.notify(
            "day_not_ready",
            f"当天日K不完整, 作业放弃: {job_id}",
            f"{why}, 已重试 {max_tries} 次, 今天不再自动重试。",
            key=f"day_not_ready:{job_id}:{today}",
            data_dir=repo.store.data_dir,
        )
    return False


def retry_aborted(
    scheduler,
    fn,
    job_id: str,
    tries: dict,
    why: str,
    *,
    give_up: tuple[str, str],
    max_tries: int,
    delay_min: int,
    data_dir,
    today: date | None = None,
) -> bool:
    '作业自报中止(如取价失败)后的有限次重试'
    today = today or date.today()
    if schedule_retry(
        scheduler, fn, job_id, tries, f"{job_id}:{today}", max_tries=max_tries, delay_min=delay_min
    ):
        logger.warning("%s: %s, %d 分钟后重试", job_id, why, delay_min)
        return True
    from app.services import ops_notify

    ops_notify.alarm(
        give_up[0],
        give_up[1],
        f"{why}; 已重试 {max_tries} 次仍失败, 今天不再自动重试",
        data_dir=data_dir,
    )
    return False
