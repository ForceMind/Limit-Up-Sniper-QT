'Vue Options API: computed 属性绝不能是"带参数的函数"'
from __future__ import annotations

import pathlib
import re
import subprocess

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


def test_app_script_is_valid_javascript(tmp_path):

    src = _extract_app_script()
    f = tmp_path / "app.js"
    f.write_text(src, encoding="utf-8")
    proc = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert proc.returncode == 0, f"用户端 app 脚本语法错误:\n{proc.stderr}"


def test_by_side_is_a_method_not_a_computed():
    '_bySide 带参数(rows), 只能是 methods'
    src = _extract_app_script()
    computed_block = _extract_block(src, "computed")
    methods_block = _extract_block(src, "methods")
    def_pattern = re.compile(r"_bySide\s*\(\s*rows\s*\)\s*\{")
    assert not def_pattern.search(computed_block), (
        "回归校验失败，请检查上方断言")
    assert def_pattern.search(methods_block), (
        "_bySide 的定义不在 methods 块里 —— 它带参数, 只能放这里")


def test_computed_functions_take_no_parameters():
    '更通用的棘轮: computed 块里任何 `名字(参数) {` 形式的定义都是可疑的 ——'
    src = _extract_app_script()
    computed_block = _extract_block(src, "computed")


    suspicious = re.findall(r"^\s{8}(\w+)\(([^)]+)\)\s*\{", computed_block, re.M)
    assert not suspicious, (
        f"computed 块里有带参数的'方法定义'写法: {suspicious} —— "
        "它们会被当成无参 getter 求值, 参数永远拿不到值, 应移到 methods")
