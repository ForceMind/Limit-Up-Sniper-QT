'AI 财务分析报告持久化存储'
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from app.services.atomic_io import atomic_write_text, path_lock

logger = logging.getLogger(__name__)

MAX_REPORTS = 20


def _path() -> Path:
    from app.config import settings
    p = settings.data_dir / "user_data" / "ai_reports.json"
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
        logger.warning("ai_reports.json 格式损坏: %s", e)
    return []


def _save_all(reports: list[dict]) -> None:
    '全量写入(裁剪到 MAX_REPORTS)'
    # 保持降序
    reports.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    if len(reports) > MAX_REPORTS:
        reports = reports[:MAX_REPORTS]
    atomic_write_text(_path(), json.dumps(reports, indent=2, ensure_ascii=False))


def save_report(report: dict) -> dict:
    '新增一条报告并持久化'
    p = _path()
    with path_lock(p):
        reports = list_reports()
        if not report.get("id"):
            # symbol 后缀不足以防撞: 同一标的在同一毫秒内两次保存(如批量/测试)仍可能
            # 撞 id, 补 uuid 短后缀彻底杜绝。
            report["id"] = (
                f"rpt_{int(time.time() * 1000)}_{report.get('symbol', 'x')}_{uuid.uuid4().hex[:6]}"
            )
        if not report.get("created_at"):
            report["created_at"] = _now_iso()
        reports.append(report)
        _save_all(reports)
    logger.info("AI 报告已保存: %s (%s), 共 %d 条", report.get("symbol"), report.get("id"), len(reports))
    return report


def delete_report(report_id: str) -> bool:
    """删除指定报告。返回是否删除成功。"""
    p = _path()
    with path_lock(p):
        reports = list_reports()
        before = len(reports)
        reports = [r for r in reports if r.get("id") != report_id]
        if len(reports) < before:
            _save_all(reports)
            return True
        return False


def clear_reports() -> int:
    """清空全部报告。返回删除数量。"""
    p = _path()
    with path_lock(p):
        reports = list_reports()
        n = len(reports)
        if n > 0:
            _save_all([])
        return n


def _now_iso() -> str:
    """当前本地时间 ISO 字符串(带秒精度,前端 toLocaleString 友好)。"""
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")
