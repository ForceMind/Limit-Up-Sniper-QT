'AI 个股分析报告持久化存储'
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_REPORTS = 50


_LOCK = threading.Lock()


def _path() -> Path:
    from app.config import settings
    p = settings.data_dir / "user_data" / "ai_stock_reports.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def list_reports() -> list[dict]:
    """返回全部报告(按 created_at 降序)。"""
    p = _path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return sorted(data, key=lambda r: r.get("created_at", ""), reverse=True)
    except Exception as e:
        logger.warning("ai_stock_reports.json 格式损坏: %s", e)
    return []


def _save_all(reports: list[dict]) -> None:
    """全量写入(裁剪到 MAX_REPORTS, 原子写)。调用方须已持 _LOCK。"""
    from app.services.atomic_io import atomic_write_text
    reports.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    if len(reports) > MAX_REPORTS:
        reports = reports[:MAX_REPORTS]
    atomic_write_text(_path(), json.dumps(reports, indent=2, ensure_ascii=False))


def save_report(report: dict) -> dict:
    """新增一条报告并持久化(读改写全程持锁, 并发不互相覆盖)。"""
    with _LOCK:
        reports = list_reports()
        if not report.get("id"):
            report["id"] = f"sar_{int(time.time() * 1000)}_{report.get('symbol', 'x')}"
        if not report.get("created_at"):
            report["created_at"] = _now_iso()
        reports.append(report)
        _save_all(reports)
    logger.info("个股报告已保存: %s (%s), 共 %d 条", report.get("symbol"), report.get("id"), len(reports))
    return report


def delete_report(report_id: str) -> bool:
    """删除指定报告。返回是否删除成功。"""
    with _LOCK:
        return _delete_report_locked(report_id)


def _delete_report_locked(report_id: str) -> bool:
    reports = list_reports()
    before = len(reports)
    reports = [r for r in reports if r.get("id") != report_id]
    if len(reports) < before:
        _save_all(reports)
        return True
    return False


def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")
