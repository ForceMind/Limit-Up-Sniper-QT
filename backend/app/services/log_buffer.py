'内存日志环形缓冲'
from __future__ import annotations

import logging
from collections import deque
from threading import Lock

_CAP = 2000
_buf: deque[dict] = deque(maxlen=_CAP)
_lock = Lock()
_installed = False

_LEVEL_CN = {"ERROR": "错误", "WARNING": "警告", "INFO": "信息", "DEBUG": "调试", "CRITICAL": "严重"}


def _level_cn(lv: str) -> str:
    return _LEVEL_CN.get(lv, lv)


def _categorize(logger_name: str, msg: str) -> str:
    """按 logger/内容推断中文分类。"""
    n, m = logger_name.lower(), msg
    if "news" in n or "新闻" in m or "快讯" in m:
        return "新闻"
    if "ai" in n or "deepseek" in m or "AI" in m or "分析" in m:
        return "AI分析"
    if "intraday" in n or "盘中" in m or "信号" in m:
        return "盘中信号"
    if "model" in n or "evolution" in n or "模型" in m or "进化" in m or "回测" in m:
        return "模型"
    if "pipeline" in n or "kline" in n or "行情" in m or "日K" in m or "enriched" in m or "同步" in m:
        return "数据同步"
    if "auth" in n or "security" in n or "登录" in m or "封禁" in m:
        return "安全"
    if "depth" in n or "lhb" in n or "龙虎榜" in m or "五档" in m:
        return "龙虎榜/盘口"
    if "scheduler" in n or "job" in n or "调度" in m:
        return "调度"
    return "系统"


import re as _re


_JOB_NAMES = {
    "_intraday_signal_job": "盘中信号轮询",
    "_barnn_scoring_job": "NN每日打分调仓",
    "_barnn_archive_job": "NN当日bar归档",
    "_barnn_live_score_job": "NN实时打分快照",
    "_barnn_neurons_job": "神经元透视生成",
    "_barnn_startup_catchup": "NN启动补偿检查",
    "_pipeline_job": "盘后数据管道",          # add_job(name=) 显式给
    "_instruments_job": "盘前个股维表同步",    # 同上
    "_depth_finalize": "五档封板判定",
    "_run_scheduled_review": "定时AI复盘",
    "_news_backlog_job": "新闻补历史",
    "_qt_data_sync": "龙虎榜同步",
    "_qt_news_sync": "新闻同步",
    "_qt_run_listed_models": "上架模型运行",
    "_control_consistency_job": "控制面一致性巡检",
    "_equity_snapshot_job": "每日权益快照",
    "_market_snapshot_persist_job": "收盘快照落盘",
}


def _job_cn(raw: str) -> str:

    fn = raw.split("<locals>.")[-1].split(" (")[0]
    return _JOB_NAMES.get(fn, fn)


# 注意: APScheduler 把 (trigger: ..., next run at: ...) 放在**引号内**的job名里,
# 正则须贪婪吃整段, _job_cn 再净化出函数名。
_EN_PATTERNS: list[tuple] = [
    (_re.compile(r'Job "(.+)" executed successfully'),
     lambda m: f"任务「{_job_cn(m.group(1))}」执行成功"),
    (_re.compile(r'Running job "(.+)" \(scheduled'),
     lambda m: f"开始执行任务「{_job_cn(m.group(1))}」"),
    (_re.compile(r'Added job "(.+)" to job store'),
     lambda m: f"已注册任务「{_job_cn(m.group(1))}」"),
    (_re.compile(r"Removed job (.+)"), lambda m: f"已移除任务 {m.group(1)}"),
    (_re.compile(r'Run time of job "(.+)" was missed'),
     lambda m: f"任务「{_job_cn(m.group(1))}」错过执行时间"),
    (_re.compile(r"Scheduler started"), lambda m: "调度器已启动"),
    (_re.compile(r"Scheduler has been shut down"), lambda m: "调度器已关闭"),
    (_re.compile(r'Job "(.+)" raised an exception'),
     lambda m: f"任务「{_job_cn(m.group(1))}」执行异常"),
    (_re.compile(r'Execution of job "(.+)" skipped: maximum number of running instances reached'),
     lambda m: f"任务「{_job_cn(m.group(1))}」跳过本轮(上轮仍在执行)"),
    (_re.compile(r"Paused scheduler job processing"), lambda m: "调度器已暂停"),
    (_re.compile(r"Resumed scheduler job processing"), lambda m: "调度器已恢复"),
    (_re.compile(r'Error submitting job "(.+)" to executor'),
     lambda m: f"任务「{_job_cn(m.group(1))}」提交执行器失败"),
    (_re.compile(r"Error notifying listener"), lambda m: "调度监听器通知失败"),
    (_re.compile(r'Adding job tentatively.*'), lambda m: "任务暂存(调度器启动后正式注册)"),
]


def _translate(msg: str) -> str:
    for pat, fn in _EN_PATTERNS:
        m = pat.search(msg)
        if m:
            try:
                return fn(m)
            except Exception:
                return msg
    return msg


class _RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            with _lock:
                msg = _translate(record.getMessage()[:1000])
                _buf.append({
                    "ts": self.format_time(record),
                    "level": _level_cn(record.levelname),
                    "level_raw": record.levelname,
                    "logger": record.name,
                    "category": _categorize(record.name, msg),
                    "msg": msg,
                })
        except Exception:
            pass

    @staticmethod
    def format_time(record: logging.LogRecord) -> str:
        import datetime
        return datetime.datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S")


def install() -> None:
    """挂到 root logger(幂等)。"""
    global _installed
    if _installed:
        return
    h = _RingHandler()
    h.setLevel(logging.INFO)
    logging.getLogger().addHandler(h)


    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _installed = True


def read(*, limit: int = 100, offset: int = 0, level: str = "", keyword: str = "", category: str = "") -> dict:
    """分页读取(最新在前), 按级别/分类/关键字筛选。"""
    with _lock:
        rows = list(_buf)
    rows.reverse()
    if level:
        rows = [r for r in rows if r.get("level_raw", r["level"]) == level.upper() or r["level"] == level]
    if category:
        rows = [r for r in rows if r.get("category") == category]
    if keyword:
        rows = [r for r in rows if keyword in r["msg"] or keyword in r["logger"]]
    total = len(rows)
    cats = sorted({r.get("category", "系统") for r in _buf})
    return {"items": rows[offset: offset + limit], "total": total, "capacity": _CAP, "categories": cats}
