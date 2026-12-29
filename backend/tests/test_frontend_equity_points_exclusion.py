'前端「累计已实现盈亏曲线」(equityPoints/equityChart) 停牌误卖冲正排除'
from __future__ import annotations

import json
import pathlib
import re
import subprocess

import pytest

_FRONT = pathlib.Path(__file__).resolve().parents[1] / "user_frontend" / "index.html"


def _extract_app_script() -> str:
    html = _FRONT.read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    for sc in scripts:
        if "dealSide" in sc:
            return sc
    raise AssertionError("找不到含 Vue app 配置的 <script> 块, 前端结构变了")


def _extract_block(src: str, key: str) -> str:
    """从 `key: {` 起, 用括号配对找到对应的 `}`, 返回整块(含首尾花括号)。"""
    idx = src.index(f"{key}:")
    brace_start = src.index("{", idx)
    depth = 0
    i = brace_start
    for i in range(brace_start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                break
    return src[brace_start:i + 1]


def _extract_function_body(block: str, name: str) -> str:

    idx = block.index(f"{name}(")
    brace_start = block.index("{", idx)
    depth = 0
    i = brace_start
    for i in range(brace_start, len(block)):
        if block[i] == "{":
            depth += 1
        elif block[i] == "}":
            depth -= 1
            if depth == 0:
                break
    return block[brace_start + 1:i]


def _run_equity_points(deals: list[dict], tmp_path) -> list[dict]:

    src = _extract_app_script()
    computed_block = _extract_block(src, "computed")
    body = _extract_function_body(computed_block, "equityPoints")

    script = f"""
'use strict';
function shortTime(t) {{ return t; }}
function equityPoints() {{
{body}
}}
const ctx = {{
  historyDeals: {json.dumps(deals, ensure_ascii=False)},
  shortTime: shortTime,
}};
process.stdout.write(JSON.stringify(equityPoints.call(ctx)));
"""
    f = tmp_path / "equity_points.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(f)], capture_output=True, text=True)
    assert proc.returncode == 0, f"equityPoints 提取脚本运行失败:\n{proc.stderr}"
    return json.loads(proc.stdout)


_REVERSAL_DEALS = [
    {"date": "2026-08-25", "time": "", "side": "BUY", "code": "600525",
     "realized_pnl": 0, "excluded_from_stats": True},
    {"date": "2026-08-25", "time": "", "side": "SELL", "code": "600525",
     "realized_pnl": 342.65, "excluded_from_stats": True},
    {"date": "2026-08-21", "time": "09:31", "side": "BUY", "code": "600525",
     "realized_pnl": 0, "excluded_from_stats": False},
]

_NORMAL_DEALS = [
    {"date": "2026-07-05", "time": "10:00", "side": "SELL", "code": "600001",
     "realized_pnl": 987.5, "excluded_from_stats": False},
    {"date": "2026-07-01", "time": "09:31", "side": "BUY", "code": "600001",
     "realized_pnl": 0, "excluded_from_stats": False},
]


def test_app_script_is_valid_javascript(tmp_path):
    src = _extract_app_script()
    f = tmp_path / "app.js"
    f.write_text(src, encoding="utf-8")
    proc = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert proc.returncode == 0, f"用户端 app 脚本语法错误:\n{proc.stderr}"


def test_equity_points_excludes_reversal_pair(tmp_path):
    """冲正配对(误卖SELL的342.65 + 冲正BUY)不该出现在累计曲线的最终值里 ——
    最终累计应为 0(该账户只有这一批交易, 且已冲正, 表现得如同从未发生)。"""
    pts = _run_equity_points(_REVERSAL_DEALS, tmp_path)


    assert len(pts) == 2, f"预期只有起点+1个未排除的数据点, 实际: {pts}"
    assert pts[-1]["v"] == pytest.approx(0.0), (
        f"冲正后累计已实现盈亏应为0(误卖的342.65已排除), 实际算出 {pts[-1]['v']}——"
        "说明 excluded_from_stats 跳过逻辑没生效, 342.65 被重新计入了曲线")


def test_equity_points_normal_cycle_unaffected(tmp_path):
    """反向测试: 没有冲正标记的正常交易, 累计曲线不受排除逻辑影响。"""
    pts = _run_equity_points(_NORMAL_DEALS, tmp_path)
    assert len(pts) == 3
    assert pts[-1]["v"] == pytest.approx(987.5)
