'用户端 vendored 前端库回归(梳理P1#6: CDN浮动版本→本地锁版本)'
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi.testclient import TestClient

import app.main as m

_VENDOR = ["vue.global.prod.js", "marked.min.js", "purify.min.js"]
_USER_FRONT = Path(__file__).resolve().parent.parent / "user_frontend"


def test_index_references_local_vendor():
    with TestClient(m.app) as c:
        html = c.get("/").text
        for f in _VENDOR:
            assert f"/static/vendor/{f}" in html, f"首页应引用本地 {f}"

        assert "unpkg.com/vue" not in html, "Vue 不应再走 unpkg 浮动版本"
        assert "jsdelivr.net/npm/marked" not in html
        assert "jsdelivr.net/npm/dompurify" not in html


def test_vendor_files_served():
    with TestClient(m.app) as c:
        for f in _VENDOR:
            r = c.get(f"/static/vendor/{f}")
            assert r.status_code == 200, f"{f}: HTTP {r.status_code}(vendor 缺失?)"
            assert len(r.content) > 10_000, f"{f} 体积异常({len(r.content)}B), 可能是错误页而非库"


def test_tailwind_cdn_removed():
    '不该再有运行时 CDN'
    html = (_USER_FRONT / "index.html").read_text(encoding="utf-8")
    assert 'src="https://cdn.tailwindcss.com"' not in html, "Tailwind Play CDN 还在, 该改的没改完"
    assert '/static/vendor/tailwind.css' in html, "本地编译产物的 <link> 没接上"


def test_tailwind_css_fingerprint_matches_index_html():
    '离线预编译的产物必须**跟得上** index.html 的最新内容'
    css_path = _USER_FRONT / "static" / "vendor" / "tailwind.css"
    assert css_path.exists(), "tailwind.css 缺失 —— 见 user_frontend/tailwind/README.md"
    css_head = css_path.read_text(encoding="utf-8")[:200]
    m_hash = re.search(r"SOURCE_SHA256:\s*([0-9a-f]{64})", css_head)
    assert m_hash, "tailwind.css 开头没有 SOURCE_SHA256 指纹(是不是手改过, 而不是用 build.js 生成的?)"

    current = hashlib.sha256((_USER_FRONT / "index.html").read_bytes()).hexdigest()
    assert m_hash.group(1) == current, (
        "index.html 改过了, 但 tailwind.css 还是旧的指纹 —— 请在 "
        "backend/user_frontend/tailwind/ 下跑 `npm run build` 后把两个文件一起提交 "
        "(见该目录 README.md)")
