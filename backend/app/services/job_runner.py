from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

from app.services import task_coordinator as tc

logger = logging.getLogger(__name__)

# 轮询间隔: 提交式任务都是人手动触发的(点"同步"), 1 秒的延迟感知不到,
# 而更短的轮询会在空闲时白白打数据库。
_POLL_SECONDS = 1.0


_FINISH_RETRY_ATTEMPTS = 3
_FINISH_RETRY_SLEEP_S = 0.5


_REAP_INTERVAL_S = 300.0      # 多久巡检一次(轮询是 1s 一圈, 不能每圈都打库)
_REAP_STALE_SECONDS = 3600.0  # 多久没终态算卡死


QUEUE_QUERY_PREFIX = "/api/pipeline/queue/jobs"

_stop = threading.Event()
_thread: threading.Thread | None = None
_last_reap_at: float | None = None


# ---------------------------------------------------------------------------
# 任务处理器注册表
# ---------------------------------------------------------------------------

def _parse_dt(v) -> datetime | None:
    'job params 经 control_store 落盘再取回, 日期一律以 ISO 字符串形式到达'
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v))


def _h_sync_daily(app_state, params: dict) -> dict:
    from app.services import kline_sync
    symbols = [str(s) for s in (params.get("symbols") or []) if s]
    if not symbols:
        raise ValueError("sync_daily 缺少 symbols")
    n = kline_sync.sync_and_persist_daily_batch(
        symbols, app_state.repo, app_state.capabilities,
        count=int(params.get("days") or 250))
    return {"symbols": symbols, "rows_written": n}


def _h_sync_index_daily(app_state, params: dict) -> dict:
    from app.services import index_sync
    n = index_sync.sync_and_persist_index_daily(
        app_state.repo, app_state.capabilities,
        start_date=_parse_dt(params.get("start")), end_date=_parse_dt(params.get("end")))
    return {"rows_written": n}


def _h_sync_etf_daily(app_state, params: dict) -> dict:
    from app.services import index_sync
    n = index_sync.sync_and_persist_etf_daily(
        app_state.repo, app_state.capabilities,
        start_date=_parse_dt(params.get("start")), end_date=_parse_dt(params.get("end")))
    return {"rows_written": n}


def _h_sync_index_instruments(app_state, params: dict) -> dict:
    from app.services import index_sync
    count = index_sync.sync_index_instruments(app_state.repo)
    return {"status": "ok", "count": count}


def _h_sync_etf_instruments(app_state, params: dict) -> dict:
    from app.services import index_sync
    count = index_sync.sync_etf_instruments(app_state.repo)
    return {"status": "ok", "count": count}


def _h_news_sync(app_state, params: dict) -> dict:

    import asyncio as _asyncio

    from app.services.ai_provider import ai_configured
    from app.services.news_ai import analyze_news_batch, persist_analysis
    from app.services.news_sync import fetch_all_sources, sync_news

    dd = str(app_state.repo.store.data_dir)
    total_news = sync_news(dd)
    analyzed = 0
    if ai_configured():
        df = fetch_all_sources(pages=1)
        if not df.is_empty():
            loop = _asyncio.new_event_loop()
            try:
                records = loop.run_until_complete(analyze_news_batch(df.to_dicts()[:80]))
            finally:
                loop.close()
            analyzed = persist_analysis(dd, records)
    return {"status": "ok", "total_news": total_news, "analyzed": analyzed,
            "ai_enabled": ai_configured()}


def _h_news_analyze_pending(app_state, params: dict) -> dict:
    """手动触发积压新闻AI分析(同上收口)。复用 `run_backlog_analysis`——worker
    的定时补分析本来就在用它, 不为这个入口另写一套分批/续跑逻辑。"""
    from app.services.news_ai import run_backlog_analysis

    dd = str(app_state.repo.store.data_dir)
    limit = int(params.get("limit") or 60)
    pending, added = run_backlog_analysis(dd, max_batches=1, batch_size=limit)
    return {"status": "ok", "analyzed": added, "pending": max(0, pending - added)}


_HANDLERS = {
    "sync_daily": _h_sync_daily,
    "sync_index_daily": _h_sync_index_daily,
    "sync_etf_daily": _h_sync_etf_daily,
    "sync_index_instruments": _h_sync_index_instruments,
    "sync_etf_instruments": _h_sync_etf_instruments,
    "news_sync": _h_news_sync,
    "news_analyze_pending": _h_news_analyze_pending,
}


def known_types() -> list[str]:
    return sorted(_HANDLERS)


def _persist_finish(data_dir, job_id: str, *, result: dict | None = None,
                    error: str = "") -> tuple[bool, str]:
    '把终态写进库'
    for attempt in range(1, _FINISH_RETRY_ATTEMPTS + 1):
        try:
            if tc.finish_job(data_dir, job_id, result=result, error=error):
                return True, "ok"
            logger.error("任务 %s 的终态被库拒绝(那行已不在 running, 可能已被回收)",
                         job_id)
            return False, "rejected"
        except tc.JobFinishError as e:
            logger.warning("任务 %s 终态写库失败(第 %d/%d 次): %s",
                           job_id, attempt, _FINISH_RETRY_ATTEMPTS, e)
            if attempt < _FINISH_RETRY_ATTEMPTS and _FINISH_RETRY_SLEEP_S > 0:
                time.sleep(_FINISH_RETRY_SLEEP_S)
    return False, "db_error"


def _alert_unpersisted(data_dir, job: dict, reason: str, intended: str,
                       detail: str) -> None:
    '终态没落地就必须留下告警'
    try:
        from app.services import alert_store
        alert_store.append_many(data_dir, [{
            "ts": int(time.time() * 1000),
            "rule_id": f"job_finish_unpersisted:{job['id']}",
            "source": "job_runner",
            "level": "error",
            "title": f"任务终态未落库({job['type']})",
            "message": (f"任务 {job['id']}({job['type']}) 的业务已执行完毕, 但终态"
                        f"「{intended}」没能写进 control.sqlite3(原因: {reason})。"
                        f"该任务在库里仍是 running, 不会被重新认领(重跑有副作用),"
                        f"将由卡死回收器按 {int(_REAP_STALE_SECONDS)}s 超时标 failed。"
                        f"执行结果见日志: {detail[:200]}"),
        }])
    except Exception as e:      # 告警写不进去也不能反过来搞挂执行循环
        logger.error("任务终态未落库告警写入失败: %s", str(e)[:120])


def _finalize(data_dir, job: dict, *, result: dict | None = None,
              error: str = "", reported_error: str | None = None) -> dict:
    """写终态并如实回报。**落不了地就不许说 done**(评审 R7 的核心修复)。"""
    intended = "failed" if error else "done"
    persisted, reason = _persist_finish(data_dir, job["id"],
                                        result=result, error=error)
    reported = error if reported_error is None else reported_error
    if persisted:
        if intended == "failed":
            logger.warning("提交式任务失败 %s(%s): %s", job["id"], job["type"], error)
            return {"id": job["id"], "status": "failed", "error": reported}
        logger.info("提交式任务完成 %s(%s): %s", job["id"], job["type"], result)
        return {"id": job["id"], "status": "done", "result": result}

    detail = error or repr(result)
    logger.error("任务 %s(%s) 已执行但终态未落库(%s), 回报 finish_unconfirmed;"
                 " 库里仍是 running, 等待卡死回收器处理", job["id"], job["type"], reason)
    _alert_unpersisted(data_dir, job, reason, intended, detail)
    return {"id": job["id"], "type": job["type"], "status": "finish_unconfirmed",
            "persisted": False, "reason": reason, "intended_status": intended,
            "result": result, "error": reported}


def run_once(data_dir, app_state) -> dict | None:
    '认领并执行一个任务'
    holder = tc.self_holder("worker")
    job = tc.claim_job(data_dir, holder, types=known_types())
    if job is None:
        return None
    handler = _HANDLERS.get(job["type"])
    if handler is None:
        # 认领了却不认识 —— 标 failed 而不是丢回队列(丢回去会被无限重认领)
        return _finalize(data_dir, job, error=f"未知任务类型: {job['type']}",
                         reported_error="unknown_type")
    try:
        result = handler(app_state, job.get("params") or {})
    except Exception as e:
        logger.warning("提交式任务执行失败 %s(%s): %r", job["id"], job["type"], e)
        return _finalize(data_dir, job, error=f"{type(e).__name__}: {e}",
                         reported_error=str(e))
    return _finalize(data_dir, job, result=result)


def maintenance_tick(data_dir, *, force: bool = False) -> int:
    '队列巡检: 把卡死的 running 行回收成 failed'
    global _last_reap_at
    now = time.monotonic()
    if not force and _last_reap_at is not None and now - _last_reap_at < _REAP_INTERVAL_S:
        return 0
    _last_reap_at = now
    n = tc.reap_stale_jobs(data_dir, stale_seconds=_REAP_STALE_SECONDS)
    if n:
        logger.error("回收 %d 个卡死任务(超过 %ds 无终态): 已标 failed, 未重排以免双执行",
                     n, int(_REAP_STALE_SECONDS))
    return n


def _reset_maintenance_clock_for_tests() -> None:
    global _last_reap_at
    _last_reap_at = None


def _loop(data_dir, app_state) -> None:
    while not _stop.is_set():
        try:
            maintenance_tick(data_dir)         # 自带节流, 绝大多数圈是个空判断
            if run_once(data_dir, app_state) is None:
                _stop.wait(_POLL_SECONDS)      # 空转时才睡, 有活就接着干
        except Exception as e:                 # 循环本身绝不能被单个任务搞挂
            logger.warning("任务执行循环异常(继续): %r", e)
            _stop.wait(_POLL_SECONDS)


def start(data_dir, app_state) -> bool:
    """在 worker/all 角色启动消费线程。返回是否真的启动了。"""
    global _thread
    from app import role
    if not role.runs_background():
        return False
    if _thread is not None and _thread.is_alive():
        return True
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(data_dir, app_state),
                               daemon=True, name="job-runner")
    _thread.start()
    logger.info("提交式任务执行器已启动(类型: %s)", ",".join(known_types()))
    return True


def stop(timeout: float = 5.0) -> None:
    _stop.set()
    t = _thread
    if t is not None and t.is_alive():
        t.join(timeout=timeout)


def submit_or_run(request, job_type: str, params: dict, runner):
    'api 端点的统一出口: 纯 api 角色提交任务, 其余角色照旧当场执行'
    from app import role
    if role.role() != role.API:
        return runner()
    dd = request.app.state.repo.store.data_dir
    jid = tc.submit_job(dd, job_type, params)
    if not jid:
        # 提交不进去就如实报错, 不要偷偷当场执行 —— 那正好绕过了收口
        raise RuntimeError("任务提交失败(control.sqlite3 不可用), 未执行")


    return {"job_id": jid, "status": "submitted",
            "query_url": f"{QUEUE_QUERY_PREFIX}/{jid}",
            "note": f"已提交给后台进程执行, 查进度: GET {QUEUE_QUERY_PREFIX}/{jid}"}
