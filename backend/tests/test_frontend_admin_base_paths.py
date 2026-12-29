'棘轮: 管理后台内的整页跳转不许硬编码绝对路径'

from __future__ import annotations

import re
from pathlib import Path

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


ALLOWED: set[tuple[str, str]] = set()


PATTERN = re.compile(
    r"""location\s*\.\s*(?:href\s*=|replace\s*\(|assign\s*\()\s*(['"])(/[^'"]*)\1"""
)


def test_no_hardcoded_absolute_admin_paths() -> None:
    if not FRONTEND_SRC.is_dir():  # pragma: no cover - 仅后端环境
        return
    offenders: list[str] = []
    for path in sorted(FRONTEND_SRC.rglob("*.ts*")):
        rel = path.relative_to(FRONTEND_SRC).as_posix()
        for m in PATTERN.finditer(path.read_text(encoding="utf-8")):
            target = m.group(2)
            if (rel, target) in ALLOWED:
                continue
            offenders.append(f"{rel}: location 跳转硬编码 {target!r}")
    assert not offenders, (
        "后台挂在动态 basename 上, 硬编码绝对路径会 404。\n"
        "改成 `${adminBase()}/xxx`(import { adminBase } from '@/lib/adminBase'),\n"
        "确实要跳站点根请登记进本测试的 ALLOWED。\n" + "\n".join(offenders)
    )


def test_ai_config_buttons_go_through_admin_base() -> None:
    """正向断言三个"去配置 AI"按钮确实经过 adminBase() —— 防止有人把跳转
    整段删掉来"修复"上面那条棘轮(空集通过是本仓踩过的坑)。"""
    targets = [
        "components/financials/AiAnalysisDialog.tsx",
        "components/stock-analysis/StockAnalysisDialog.tsx",
        "components/screener/StrategyBuilderDialog.tsx",
    ]
    for rel in targets:
        path = FRONTEND_SRC / rel
        if not path.is_file():  # pragma: no cover
            continue
        text = path.read_text(encoding="utf-8")
        assert "${adminBase()}/settings?tab=ai" in text, f"{rel} 丢了 adminBase 跳转"
        assert "from '@/lib/adminBase'" in text, f"{rel} 少了 adminBase import"
