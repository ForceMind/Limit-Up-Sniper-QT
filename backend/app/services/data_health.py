'数据健康中心: 各数据集的日期/覆盖率/状态/原因, 与状态变化告警'

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path

logger = logging.getLogger(__name__)

OK, DEGRADED, STALE, UNAVAILABLE = "ok", "degraded", "stale", "unavailable"
_RANK = {OK: 0, DEGRADED: 1, STALE: 2, UNAVAILABLE: 3}

THIN_RATIO = 0.8  # 某日行数低于"近期最大行数"的此比例 → 视为稀疏/残缺
WINDOW_DAYS = 12  # 取最近多少个日期做参照
CHECK_DAYS = 5  # 检查最近几个应有交易日是否齐全
SETTLED_AFTER = dtime(16, 0)
REALTIME_MAX_AGE_S = 180
REMIND_EVERY_S = 6 * 3600  # 持续异常时的提醒间隔


def _item(key: str, label: str, status: str, reason: str = "", as_of=None, **detail) -> dict:
    return {
        "key": key,
        "label": label,
        "status": status,
        "reason": reason,
        "as_of": str(as_of) if as_of else None,
        "detail": detail,
    }


def worst(items: list[dict]) -> str:
    return max((i["status"] for i in items), key=lambda s: _RANK[s], default=OK)


def expected_settled_day(now: datetime, is_trading_day, prev_trading_day) -> date:

    d = now.date()
    if is_trading_day(d) and now.time() >= SETTLED_AFTER:
        return d
    return prev_trading_day(d)


def _recent_trading_days(end: date, n: int, prev_trading_day) -> list[date]:
    out, d = [end], end
    for _ in range(n - 1):
        d = prev_trading_day(d)
        out.append(d)
    return out


def check_rows_by_date(
    key: str, label: str, counts: dict[str, int], expected: date, prev_trading_day
) -> dict:
    """按"每个日期的行数"体检一张日线类表。"""
    if not counts:
        return _item(key, label, UNAVAILABLE, "没有任何日期的数据")
    ref = max(counts.values())
    full = sorted(d for d, n in counts.items() if n >= ref * THIN_RATIO)
    latest_full = full[-1] if full else None
    want = [d.isoformat() for d in _recent_trading_days(expected, CHECK_DAYS, prev_trading_day)]
    thin = [
        {"day": d, "rows": counts[d]} for d in want if d in counts and counts[d] < ref * THIN_RATIO
    ]
    missing = [d for d in want if d not in counts]
    detail = dict(expected=expected.isoformat(), ref_rows=ref, thin_days=thin, missing_days=missing)
    if latest_full is None or latest_full < expected.isoformat():
        return _item(
            key,
            label,
            STALE,
            f"最近一个完整交易日是 {latest_full}, 应有 {expected}(完整=行数≥近期最大 {ref} 的"
            f" {int(THIN_RATIO * 100)}%)",
            latest_full,
            **detail,
        )
    if thin or missing:
        parts = [f"{t['day']} 仅 {t['rows']} 行" for t in thin] + [f"{d} 缺失" for d in missing]
        return _item(
            key,
            label,
            DEGRADED,
            "近 %d 个交易日有缺口: %s" % (CHECK_DAYS, "; ".join(parts)),
            latest_full,
            **detail,
        )
    return _item(key, label, OK, "", latest_full, **detail)


def _daily_counts(repo) -> dict[str, int]:
    rows = repo.execute_all(
        f"SELECT date, COUNT(*) FROM kline_daily GROUP BY date ORDER BY date DESC LIMIT {WINDOW_DAYS}"
    )
    return {str(r[0])[:10]: int(r[1]) for r in rows}


def _enriched_counts(data_dir) -> dict[str, int]:
    import polars as pl

    base = Path(data_dir) / "kline_daily_enriched"
    out: dict[str, int] = {}
    for d in sorted(p.name[5:] for p in base.glob("date=*"))[-WINDOW_DAYS:]:
        part = base / f"date={d}" / "part.parquet"
        out[d] = int(pl.scan_parquet(str(part)).select(pl.len()).collect().item())
    return out


def _check_tables(repo, now, cal) -> list[dict]:
    out = []
    expected = expected_settled_day(now, cal["is_trading_day"], cal["prev_trading_day"])
    for key, label, fn in (
        ("daily_k", "全市场日K", lambda: _daily_counts(repo)),
        ("enriched", "日线指标(enriched)", lambda: _enriched_counts(repo.store.data_dir)),
    ):
        try:
            out.append(check_rows_by_date(key, label, fn(), expected, cal["prev_trading_day"]))
        except Exception as e:
            logger.warning("数据体检[%s]失败: %s", key, e)
            out.append(
                _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")
            )
    return out


def _check_gaps(data_dir) -> dict:
    '日K缺口表(被容忍/上抛的在市缺口, 下次批量同步自动补拉)与"疑似未上市"代码(必盈日K接口回 503 且本地无任何历史)'
    key, label = "daily_gaps", "日K缺口标的"
    try:
        from app.services import daily_sync_guard as g

        gaps = g.load_gaps(data_dir)
        pending = g.load_pending(data_dir)
        extra = {"pending_listing": sorted(pending)[:20], "pending_listing_count": len(pending)}
        note = (
            f"另有 {len(pending)} 只疑似未上市(日K接口回 503 且本地无历史, 不算缺口): {', '.join(sorted(pending)[:10])}"
            if pending
            else ""
        )
        if not gaps:
            return _item(key, label, OK, note, **extra)
        repeated = sorted(s for s, v in gaps.items() if v.get("attempts", 0) >= g.MAX_GAP_ATTEMPTS)
        since = min(v["since"] for v in gaps.values())
        reason = f"{len(gaps)} 只在市标的日K有缺口(最早自 {since}), 下次批量同步自动补拉"
        if repeated:
            reason += f"; 其中 {len(repeated)} 只已连续失败 ≥{g.MAX_GAP_ATTEMPTS} 次(现在每天只重试一次), 需关注: {', '.join(repeated[:10])}"
        if note:
            reason += "; " + note
        return _item(
            key,
            label,
            DEGRADED,
            reason,
            since,
            count=len(gaps),
            repeated=repeated,
            sample=sorted(gaps)[:10],
            **extra,
        )
    except Exception as e:
        logger.warning("数据体检[daily_gaps]失败: %s", e)
        return _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")


def _manual_run_done_after(data_dir, since_iso) -> str | None:
    """手动触发的管道(`sync_pipeline`)不进任务列表; 它的阶段轨迹落了盘。最近一条是 done 且文件修改时间晚于定时任务那次失败 → 返回完成时间文本。"""
    if not data_dir or not since_iso:
        return None
    try:
        import time as _t
        from datetime import datetime as _dt
        from pathlib import Path as _P

        from app.services import pipeline_trace

        tail = pipeline_trace.read_tail(data_dir, 1)
        if not tail or tail[-1].get("stage") != "done":
            return None
        mtime = (_P(data_dir) / pipeline_trace.FILE).stat().st_mtime
        if mtime <= _dt.fromisoformat(str(since_iso).replace("Z", "+00:00")).timestamp():
            return None
        return _t.strftime("%m-%d %H:%M", _t.localtime(mtime))
    except Exception:
        return None


def _check_pipeline(now, cal, scheduler, data_dir=None) -> dict:
    key, label = "pipeline", "盘后数据管道"
    try:
        from app.services.pipeline_jobs import job_store

        jobs = [s for s in job_store.list_recent(30) if s.get("type", "pipeline") == "pipeline"]
        nxt = None
        if scheduler is not None:
            for j in scheduler.get_jobs():
                if j.id == "daily_pipeline":
                    nxt = str(j.next_run_time)
        if not jobs:
            return _item(key, label, UNAVAILABLE, "没有找到任何一次盘后管道运行记录", next_run=nxt)
        last = jobs[0]
        fails = 0
        for j in jobs:
            if j.get("status") == "succeeded":
                break
            fails += 1
        detail = dict(
            last_status=last.get("status"),
            last_started=last.get("started_at"),
            last_stage=last.get("stage"),
            consecutive_not_succeeded=fails,
            next_run=nxt,
        )
        if last.get("status") == "succeeded":
            return _item(key, label, OK, "", last.get("finished_at"), **detail)
        if last.get("status") in ("running", "pending"):
            return _item(key, label, OK, "正在运行", last.get("started_at"), **detail)
        manual = _manual_run_done_after(data_dir, last.get("finished_at") or last.get("started_at"))
        if manual:
            return _item(
                key,
                label,
                OK,
                f"最近一次定时管道{last.get('status')}(停在 {last.get('stage')}), 但之后 {manual} 手动运行已完成",
                last.get("started_at"),
                manual_done_at=manual,
                **detail,
            )
        return _item(
            key,
            label,
            DEGRADED,
            f"最近一次盘后管道{last.get('status')}(停在 {last.get('stage')}): "
            f"{last.get('error') or '无错误信息'}; 连续 {fails} 次未成功",
            last.get("started_at"),
            **detail,
        )
    except Exception as e:
        logger.warning("数据体检[pipeline]失败: %s", e)
        return _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")


def _check_upstream() -> dict:
    """上游状态只看必盈(行情主源)的熔断器; 新闻/指数等镜像源互为兜底, 常态抖动, 只列明细不定状态。"""
    key, label = "upstream", "上游取数(必盈)"
    try:
        from app.data_providers import http_client

        stats = http_client.all_stats()
        brief = {
            n: {
                **{
                    k: s.get(k)
                    for k in (
                        "requests",
                        "errors",
                        "http_4xx",
                        "short_circuited",
                        "breaker_state",
                        "rpm_used_1min",
                    )
                },
                **{
                    k: v for k, v in s.items() if k.startswith("fail_") or k == "recent_failures"
                },  # 传输层失败的类型分布
            }
            for n, s in stats.items()
        }
        by = stats.get("biying")
        if by is None:
            return _item(key, label, OK, "本进程尚未请求过必盈", sources=brief)
        if by.get("breaker_state") != "closed":
            return _item(
                key,
                label,
                DEGRADED,
                f"必盈熔断器未闭合({by.get('breaker_state')}), 取数被短路",
                sources=brief,
            )
        return _item(key, label, OK, "", sources=brief)
    except Exception as e:
        logger.warning("数据体检[upstream]失败: %s", e)
        return _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")


def _check_archive(data_dir: Path, now, cal) -> dict | None:
    key, label = "barnn_archive", "5分钟K归档(bar-NN)"
    bdir = Path(data_dir) / "barnn"
    if not bdir.exists():
        return None
    try:
        from app.services import bar_nn_archive as arc

        expected = expected_settled_day(now, cal["is_trading_day"], cal["prev_trading_day"])
        have = sorted(p.stem[5:] for p in bdir.glob("bars_*.parquet"))
        miss = [
            d.isoformat()
            for d in arc.missing_days(bdir, CHECK_DAYS, cal["is_trading_day"], today=now.date())
        ]
        latest = f"{have[-1][:4]}-{have[-1][4:6]}-{have[-1][6:]}" if have else None
        # 覆盖率: 与夜间对账同一窗口(近 RECONCILE_DAYS 个交易日)同一判据, 体检看到的就是对账要补的
        win = arc.recent_trading_days(arc.RECONCILE_DAYS, cal["is_trading_day"], today=now.date())
        cov = arc.low_coverage_days(bdir, [d for d in win if d.isoformat() not in miss])
        low = ["%s(%d/%d)" % (x["day"], x["symbols"], x["ref"]) for x in cov["low"]]
        unk = ["%s(%s)" % (x["day"], x["error"]) for x in cov["unknown"]]
        detail = dict(missing_days=miss, archives=len(have), low_coverage=cov["low"], coverage_unknown=cov["unknown"])
        msgs = []
        if miss:
            msgs.append("近 %d 个交易日归档缺失或残缺: %s" % (CHECK_DAYS, ", ".join(miss)))
        if low:
            msgs.append("覆盖率偏低: %s" % ", ".join(low))
        if unk:
            msgs.append("覆盖率无法判定(读归档失败): %s" % ", ".join(unk))
        if msgs:
            return _item(key, label, DEGRADED, "; ".join(msgs), latest, **detail)
        return _item(key, label, OK, "", latest, expected=expected.isoformat(), **detail)
    except Exception as e:
        logger.warning("数据体检[barnn_archive]失败: %s", e)
        return _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")


def _check_realtime(now, cal) -> dict:
    key, label = "realtime", "全市场实时快照"
    try:
        if not cal["is_trading_time"](now):
            return _item(key, label, OK, "非交易时段, 不检查")
        from app.services.market_snapshot import snapshot_age_s

        age = snapshot_age_s()
        if age is None:
            return _item(key, label, UNAVAILABLE, "交易时段内没有快照")
        if age > REALTIME_MAX_AGE_S:
            return _item(
                key,
                label,
                STALE,
                f"快照已 {int(age)} 秒没有刷新(>{REALTIME_MAX_AGE_S}s)",
                age_s=int(age),
            )
        return _item(key, label, OK, "", age_s=int(age))
    except Exception as e:
        logger.warning("数据体检[realtime]失败: %s", e)
        return _item(key, label, UNAVAILABLE, f"体检失败: {type(e).__name__}: {str(e)[:100]}")


def _calendar() -> dict:
    from app.services import trade_calendar as tc

    return {
        "is_trading_day": tc.is_trading_day,
        "prev_trading_day": tc.prev_trading_day,
        "is_trading_time": tc.is_trading_time,
    }


def _notifier_status(data_dir) -> dict:
    """外发通道状态; 读取失败时如实标 error, 不伪装成未配置。"""
    try:
        from app.services import ops_notify

        return ops_notify.status(data_dir)
    except Exception as e:
        logger.warning("读取运维外发状态失败: %s", e)
        return {"configured": None, "last": None, "recent": [], "error": str(e)[:120]}


def compute_health(
    repo, scheduler=None, now: datetime | None = None, cal: dict | None = None
) -> dict:
    """生成体检结果。纯读取, 不写任何文件。"""
    from app.services.trade_calendar import cn_now

    now = now or cn_now().replace(tzinfo=None)
    cal = cal or _calendar()
    items = _check_tables(repo, now, cal)
    items.append(_check_gaps(repo.store.data_dir))
    items.append(_check_pipeline(now, cal, scheduler, repo.store.data_dir))
    items.append(_check_upstream())
    arc_item = _check_archive(repo.store.data_dir, now, cal)
    if arc_item is not None:
        items.append(arc_item)
    items.append(_check_realtime(now, cal))
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "overall": worst(items),
        "items": items,
        "notifier": _notifier_status(repo.store.data_dir),
    }


# ---------------------------------------------------------------------------
# 状态变化告警
# ---------------------------------------------------------------------------


def _state_path(data_dir) -> Path:
    return Path(data_dir) / "data_health_state.json"


def load_state(data_dir) -> dict:
    try:
        return json.loads(_state_path(data_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("读取数据体检状态失败(按空处理, 可能重复告警一次): %s", e)
        return {}


def _save_state(data_dir, state: dict) -> None:
    p = _state_path(data_dir)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".dh_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def plan_alerts(health: dict, state: dict, now_ts: float) -> tuple[list[dict], dict]:
    """由体检结果和上次状态算出要写的告警与新状态。只在**状态变化**或**持续异常满 6 小时**时出告警。"""
    alerts, new_state = [], {}
    for it in health["items"]:
        key, st = it["key"], it["status"]
        prev = state.get(key) or {"status": OK, "since": now_ts, "last_alert": 0}
        if st == OK:
            if prev["status"] != OK:
                alerts.append(
                    {
                        "rule_id": f"data_health:{key}",
                        "level": "info",
                        "title": f"数据已恢复: {it['label']}",
                        "message": f"{it['label']} 恢复正常(此前状态 {prev['status']})。",
                    }
                )
            new_state[key] = {
                "status": OK,
                "since": now_ts if prev["status"] != OK else prev["since"],
                "last_alert": 0,
            }
            continue
        changed = st != prev["status"]
        remind = (not changed) and now_ts - float(prev.get("last_alert") or 0) >= REMIND_EVERY_S
        if changed or remind:
            alerts.append(
                {
                    "rule_id": f"data_health:{key}",
                    "level": "warning" if st == DEGRADED else "error",
                    "title": f"数据异常: {it['label']} — {st}",
                    "message": it["reason"] or st,
                }
            )
        new_state[key] = {
            "status": st,
            "since": prev["since"] if not changed else now_ts,
            "last_alert": now_ts if (changed or remind) else prev.get("last_alert", 0),
        }
    return alerts, new_state


def run_check(repo, scheduler=None) -> dict:
    """调度入口: 体检 → 状态变化写应用内告警。任何一步失败都记日志, 不抛(不拖垮调度器)。"""
    health = compute_health(repo, scheduler)
    try:
        data_dir = repo.store.data_dir
        now_ts = time.time()
        alerts, new_state = plan_alerts(health, load_state(data_dir), now_ts)
        if alerts:
            from app.services import alert_store

            alert_store.append_many(
                data_dir, [{"ts": int(now_ts * 1000), "source": "data_health", **a} for a in alerts]
            )
            logger.warning(
                "数据体检: 写入 %d 条告警: %s", len(alerts), [a["title"] for a in alerts]
            )
            from app.services import ops_notify

            for a in alerts:
                ops_notify.notify(
                    "data_health", a["title"], a["message"],
                    key=f"{a['rule_id']}:{a['title']}", data_dir=data_dir,
                )
        _save_state(data_dir, new_state)
    except Exception as e:
        logger.warning("数据体检告警写入失败: %s", e)
    return health


def register_job(scheduler, repo) -> None:
    """注册体检任务: 启动后 90 秒首检, 之后每 10 分钟一次(任何日子都跑, 内部按交易日历判断是否应有数据)。"""
    from datetime import timedelta

    scheduler.add_job(
        run_check,
        "interval",
        args=[repo, scheduler],
        minutes=10,
        id="data_health_check",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        replace_existing=True,
        next_run_time=datetime.now() + timedelta(seconds=90),
    )


__all__ = ["compute_health", "plan_alerts", "register_job", "run_check", "worst"]
