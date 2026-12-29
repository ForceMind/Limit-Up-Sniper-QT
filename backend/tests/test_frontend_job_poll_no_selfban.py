from __future__ import annotations

import re
from pathlib import Path

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
DATA_PAGE = FRONTEND_SRC / "pages" / "Data.tsx"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    return re.sub(r"(?m)//.*$", "", src)


def test_job_404_detected_by_status_not_substring() -> None:
    if not DATA_PAGE.is_file():  # pragma: no cover - 仅后端环境
        return
    src = _strip_comments(DATA_PAGE.read_text(encoding="utf-8"))
    assert "status === 404" in src, "job 消失的判据应看 HTTP 状态码"
    assert "ApiError" in src, "应 import ApiError 才拿得到 status"
    assert not re.search(r"/404/\s*\.test", src), \
        "又退回 /404/.test(message) —— 后端 detail 是 'job not found', 永远匹配不上"


def test_job_poll_stops_on_error() -> None:
    """第二道闸: 出错必须停轮询, 否则未识别的错误码会再次打到反扫描阈值。"""
    if not DATA_PAGE.is_file():  # pragma: no cover
        return
    src = _strip_comments(DATA_PAGE.read_text(encoding="utf-8"))
    assert re.search(r"q\.state\.status\s*===\s*['\"]error['\"]\s*\)\s*return false", src), \
        "refetchInterval 缺少 error 早退 —— 失败请求会被每秒无限重试"


def test_selfban_scenario_is_real() -> None:
    """守住"这为什么值得修": 反扫描确实会在 30 次 404 后封禁。

    如果哪天阈值调高/该路径改成豁免, 这条会红, 提示回来复核上面两道闸还需不需要
    (而不是让一条失去前提的棘轮长期空转)。
    """
    import tempfile

    from app.services import security_guard as sg

    sg._err_hits.clear()
    try:
        d = tempfile.mkdtemp()
        ip = "203.0.113.9"
        hits = 0
        for _ in range(60):
            hits += 1
            sg.note_error_response(d, ip, 404)
            if sg.is_banned(d, ip):
                break
        assert sg.is_banned(d, ip), "反扫描没触发, 上面两道闸的前提变了, 回来复核"
        assert hits <= 30, f"{hits} 次才封禁, 与 _ERR_THRESHOLD=30 不符"
    finally:
        sg._err_hits.clear()
