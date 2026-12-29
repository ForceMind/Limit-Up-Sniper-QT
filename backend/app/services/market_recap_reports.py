'AI 大盘复盘报告持久化存储'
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
    p = settings.data_dir / "user_data" / "ai_market_recaps.json"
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
        logger.warning("ai_market_recaps.json 格式损坏: %s", e)
    return []


def _save_all(reports: list[dict]) -> None:
    """全量写入(裁剪到 MAX_REPORTS)。

    ⚠️ 调用方必须已持有 `path_lock(_path())`(见 ai_reports._save_all 同名注释,
    两个模块结构对称, 互斥职责同样收在调用方)。
    """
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
            # 纯毫秒时间戳无 symbol/uuid 区分, 并发写入(手动保存撞上定时复盘同一毫秒)
            # 有同 id 风险, 补 uuid 短后缀。
            report["id"] = f"mkr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        if not report.get("created_at"):
            report["created_at"] = _now_iso()
        reports.append(report)
        _save_all(reports)
    logger.info("市场复盘已保存: %s (as_of=%s), 共 %d 条",
                report.get("id"), report.get("as_of"), len(reports))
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


def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")
