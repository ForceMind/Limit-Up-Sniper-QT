#!/usr/bin/env python3
'单一版本源同步器'
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "VERSION"

# (文件, 匹配正则, 替换模板) —— 正则第1组是版本号本身
TARGETS = [
    (ROOT / "backend" / "app" / "__init__.py",
     re.compile(r'(__version__\s*=\s*")([^"]+)(")'), r"\g<1>{v}\g<3>"),
    (ROOT / "backend" / "pyproject.toml",
     re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")'), r"\g<1>{v}\g<3>"),
    (ROOT / "frontend" / "package.json",
     re.compile(r'("version"\s*:\s*")([^"]+)(")'), r"\g<1>{v}\g<3>"),
    # 锁文件里有几百个 `version = "..."`, 必须锚定到本项目的 package 条目
    (ROOT / "backend" / "uv.lock",
     re.compile(r'(name = "limit-up-sniper-backend"\r?\nversion = ")([^"]+)(")'),
     r"\g<1>{v}\g<3>"),
]

SEMVER = re.compile(r"^\d+\.\d+\.\d+([.-][0-9A-Za-z.]+)?$")


def read_source() -> str:
    if not VERSION_FILE.exists():
        sys.exit(f"[版本同步] 缺 {VERSION_FILE}")
    v = VERSION_FILE.read_text(encoding="utf-8").strip().lstrip("v")
    if not SEMVER.match(v):
        sys.exit(f"[版本同步] VERSION 内容非法: {v!r}(应为纯 semver, 如 0.1.135)")
    return v


def current_of(path: Path, pattern: re.Pattern) -> str | None:
    if not path.exists():
        return None
    m = pattern.search(path.read_text(encoding="utf-8"))
    return m.group(2) if m else None


def main() -> int:
    check = "--check" in sys.argv
    want = read_source()
    mismatches = []
    for path, pattern, template in TARGETS:
        cur = current_of(path, pattern)
        if cur is None:
            mismatches.append(f"{path.relative_to(ROOT)}: 未找到版本字段")
            continue
        if cur == want:
            continue
        if check:
            mismatches.append(f"{path.relative_to(ROOT)}: {cur} != {want}")
        else:
            text = path.read_text(encoding="utf-8")
            text = pattern.sub(template.format(v=want), text, count=1)
            path.write_text(text, encoding="utf-8")
            print(f"[版本同步] {path.relative_to(ROOT)}: {cur} -> {want}")

    if check and mismatches:
        print(f"[版本同步] 不一致(真源 VERSION={want}):", file=sys.stderr)
        for m in mismatches:
            print("  -", m, file=sys.stderr)
        print("  修复: python scripts/sync_version.py", file=sys.stderr)
        return 1
    if check:
        print(f"[版本同步] OK, 全部 = {want}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
