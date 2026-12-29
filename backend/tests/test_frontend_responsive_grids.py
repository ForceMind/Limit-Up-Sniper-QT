from __future__ import annotations

import re
from pathlib import Path

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


ALLOWED: dict[str, int] = {
    "components/DatePicker.tsx": 3,


    "components/models/DecisionCalendar.tsx": 2,
    "pages/Dashboard.tsx": 1,
    "pages/ConceptAnalysis.tsx": 2,
    "pages/IndustryAnalysis.tsx": 2,
}

RE_WIDE = re.compile(r'(?<![:\w-])grid-cols-(?:[4-9]|1[0-9])\b')
RE_BREAKPOINT = re.compile(r'\b(?:sm|md|lg|xl|2xl):grid-cols-')
RE_CLASSNAME = re.compile(r'className\s*=\s*(?:"([^"]*)"|\{`([^`]*)`\})', re.DOTALL)


def test_wide_grids_are_responsive_or_registered() -> None:
    if not FRONTEND_SRC.is_dir():  # pragma: no cover - 仅后端环境
        return
    offenders: list[str] = []
    counts: dict[str, int] = {}
    for path in sorted(FRONTEND_SRC.rglob("*.tsx")):
        rel = path.relative_to(FRONTEND_SRC).as_posix()
        text = path.read_text(encoding="utf-8")
        for m in RE_CLASSNAME.finditer(text):
            cls = m.group(1) or m.group(2) or ""
            if RE_WIDE.search(cls) and not RE_BREAKPOINT.search(cls):
                counts[rel] = counts.get(rel, 0) + 1
                if counts[rel] > ALLOWED.get(rel, 0):
                    line = text[: m.start()].count("\n") + 1
                    offenders.append(f"{rel}:{line}: {cls.strip()[:80]!r}")
    assert not offenders, (
        "发现无响应式断点的 ≥4 列 grid —— 手机上会塌版(溢出叠压/逐字竖排)。\n"
        "改成 `grid-cols-2 lg:grid-cols-N` 这类写法; 语义上必须固定列数的(日历/图表柱)\n"
        "登记进本测试 ALLOWED 并注明理由。\n" + "\n".join(offenders)
    )


def test_allowed_counts_not_inflated() -> None:
    """登记额度必须贴着实际用量 —— 防止某文件删掉了固定 grid 后额度还留着,
    给未来的新违规当掩护(空额度 = 失效的棘轮)。"""
    if not FRONTEND_SRC.is_dir():  # pragma: no cover
        return
    for rel, quota in ALLOWED.items():
        path = FRONTEND_SRC / rel
        assert path.is_file(), f"ALLOWED 里的 {rel} 已不存在, 删掉这行"
        text = path.read_text(encoding="utf-8")
        actual = 0
        for m in RE_CLASSNAME.finditer(text):
            cls = m.group(1) or m.group(2) or ""
            if RE_WIDE.search(cls) and not RE_BREAKPOINT.search(cls):
                actual += 1
        assert actual == quota, (
            f"{rel}: 登记额度 {quota} ≠ 实际 {actual} —— 同步 ALLOWED(额度只准贴着实际)"
        )
