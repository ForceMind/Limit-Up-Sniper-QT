from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

HTML = Path(__file__).resolve().parents[1] / "backend" / "user_frontend" / "index.html"


def _block_names(script_text: str, key: str) -> set[str]:
    '提取 computed/methods 块内 8 空格缩进的顶层成员名(shorthand 或 key: 形式)'
    start = re.search(rf"\n      {key}:\s*\{{", script_text)
    if not start:
        return set()
    tail = script_text[start.end():]
    nxt = re.search(r"\n      (?:computed|methods|data|watch|mounted|created|props|components)\b",
                    tail)
    region = tail[: nxt.start()] if nxt else tail
    names = set(re.findall(r"(?m)^        ([A-Za-z_$][\w$]*)\s*\(", region))
    names |= set(re.findall(r"(?m)^        ([A-Za-z_$][\w$]*)\s*:", region))
    return names


def _check_computed_not_called(text: str, blocks: list[str]) -> int:

    template = re.sub(r"<script(?![^>]*\bsrc=)[^>]*>.*?</script>", "", text,
                      flags=re.DOTALL | re.IGNORECASE)
    fails = 0
    for code in blocks:
        computed = _block_names(code, "computed")
        methods = _block_names(code, "methods")
        for name in sorted(computed - methods):   # 同名也在 methods 则不判(极少见)
            if re.search(rf"[^\w.$]{re.escape(name)}\s*\(", template):
                print(f"[用户端模板] 错误: computed『{name}』被当函数调用 name() —— "
                      f"computed 是属性, 去掉括号按属性访问(否则运行时 is not a function 崩页)")
                fails += 1
    return fails


def main() -> int:
    text = HTML.read_text(encoding="utf-8")
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", text,
                        flags=re.DOTALL | re.IGNORECASE)
    blocks = [b for b in blocks if b.strip()]
    if not blocks:
        print(f"[用户端语法] 未找到内联脚本: {HTML}")
        return 1
    failed = 0
    for i, code in enumerate(blocks, 1):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(code)
            tmp = f.name
        try:
            r = subprocess.run(["node", "--check", tmp], capture_output=True,
                               text=True, timeout=60, shell=(sys.platform == "win32"))
            if r.returncode != 0:
                failed += 1
                print(f"[用户端语法] 第{i}个<script>块语法错误:\n{r.stderr.strip()[:2000]}")
        finally:
            Path(tmp).unlink(missing_ok=True)
    if failed:
        print(f"[用户端语法] FAIL: {failed}/{len(blocks)} 个脚本块未通过")
        return 1
    tmpl_fails = _check_computed_not_called(text, blocks)
    if tmpl_fails:
        print(f"[用户端模板] FAIL: {tmpl_fails} 处 computed 被当函数调用")
        return 1
    print(f"[用户端语法] OK: {len(blocks)} 个脚本块全部通过 node --check + computed 调用守卫")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
