from __future__ import annotations

import re
from pathlib import Path

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _read(rel: str) -> str:
    p = FRONTEND_SRC / rel
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _strip_comments(src: str) -> str:
    '去掉 // 行注释和 /* */ 块注释, 只留真代码'
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    src = re.sub(r"(?m)//.*$", "", src)
    return src


def test_api_throws_apierror_with_status() -> None:
    src = _strip_comments(_read("lib/api.ts"))
    if not src:  # pragma: no cover - 仅后端环境
        return
    assert "class ApiError" in src, "api.ts 应定义带状态码的 ApiError"
    assert re.search(r"throw new ApiError\(\s*res\.status", src), \
        "request() 应 throw ApiError(res.status, ...), 别再退回 new Error(msg) 丢状态码"
    assert "throw new Error(msg)" not in src, \
        "request() 又退回了 throw new Error(msg) —— 状态码会再次丢失"


def test_interceptor_uses_status_not_401_substring() -> None:
    src = _strip_comments(_read("main.tsx"))
    if not src:  # pragma: no cover
        return
    assert "status === 401" in src, "认证拦截器应按 HTTP 状态码判 401"
    assert "ApiError" in src, "main.tsx 应 import 并识别 ApiError"

    assert "includes('401')" not in src and 'includes("401")' not in src, \
        "还在用 msg.includes('401') —— 业务报错带 401 字样会误踢用户下线"
