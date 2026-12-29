'棘轮: 用户端接口层(app/api/user_bff)不许"吞掉异常、回空数据冒充没有"'
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "app" / "api" / "user_bff"

OK = "合理降级, 保留"


ALLOWED: dict[str, tuple[int, str]] = {

    "common.py::collect_block": (1, OK + ": 聚合快照唯一降级出口, 失败块置 None 并记入 degraded_blocks"),

    "market.py::quant_stock_minute": (1, OK + ": 查'最近有分钟K的日期'失败时改用请求带的 date"),
    "snapshot.py::_market_breadth_snapshot": (
        2, OK + ": 实时宽度失败回退日线(带 source 标记); 涨停数取实时池失败沿用快照值"),
    "snapshot.py::_scheduler_payload": (1, OK + ": 下次新闻时间取不到时留空(前端显示'—')"),
    "common.py::_recommendations_payload": (
        1, OK + ": 日线策略回放里单个模型跑失败时跳过(当前无日线模型走此路径, 硬闸关着)"),
    "account.py::_realtime_prices": (1, OK + ": 实时价失败回退日K, 响应带 price_source 标记"),
    "common.py::_instrument_names": (1, OK + ": 取不到股票名时显示代码, 不影响数值"),
    "snapshot.py::_app_version": (1, OK + ": 版本号, 非业务数据"),
    "analysis.py::quant_diagnose.stream_gen": (2, OK + ": 流式诊断里解析单行/写共享报告池失败, 不影响已推给用户的正文"),
}


def _is_broad(h: ast.ExceptHandler) -> bool:
    if h.type is None:
        return True
    elts = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
    return any(isinstance(e, ast.Name) and e.id in ("Exception", "BaseException") for e in elts)


def _raises(h: ast.ExceptHandler) -> bool:
    return any(isinstance(n, ast.Raise) for stmt in h.body for n in ast.walk(stmt))


def _silent_handlers(source: str, filename: str) -> Counter:
    """返回 Counter{"文件::函数": 处数}, 只数"宽泛捕获且处理体里没有 raise"的。"""
    out: Counter = Counter()

    def visit(node: ast.AST, func: str | None) -> None:
        for ch in ast.iter_child_nodes(node):
            fn = func
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn = ch.name if func is None else f"{func}.{ch.name}"
            if isinstance(ch, ast.ExceptHandler) and _is_broad(ch) and not _raises(ch):
                out[f"{filename}::{fn or '<module>'}"] += 1
            visit(ch, fn)

    visit(ast.parse(source), None)
    return out


def _scan_package() -> tuple[Counter, int]:
    total: Counter = Counter()
    files = sorted(PKG.glob("*.py"))
    for f in files:
        total.update(_silent_handlers(f.read_text(encoding="utf-8"), f.name))
    return total, len(files)


def test_scanner_flags_silent_return_and_accepts_unavailable():
    """扫描器自检: 防"什么都扫不到所以永远绿"的假棘轮。"""
    bad = (
        "def f():\n"
        "    try:\n        x()\n"
        "    except Exception:\n        return []\n"
        "def g():\n"
        "    try:\n        x()\n"
        "    except (ValueError, Exception) as e:\n        log(e)\n"
        "def h():\n"
        "    try:\n        x()\n"
        "    except:\n        pass\n"
    )
    good = (
        "def f():\n"
        "    try:\n        x()\n"
        "    except Exception as e:\n        raise unavailable('失败') from e\n"
        "def g():\n"
        "    try:\n        x()\n"
        "    except ValueError:\n        return []\n"
    )
    assert _silent_handlers(bad, "t.py") == Counter({"t.py::f": 1, "t.py::g": 1, "t.py::h": 1})
    assert _silent_handlers(good, "t.py") == Counter()


def test_user_bff_broad_excepts_raise_or_are_registered():
    actual, n_files = _scan_package()
    assert n_files >= 6, f"只扫到 {n_files} 个文件, 路径可能错了: {PKG}"

    problems: list[str] = []
    for key, n in sorted(actual.items()):
        if key not in ALLOWED:
            problems.append(
                f"{key} 新增 {n} 处吞异常 —— 取数失败请用 `raise unavailable(\"中文原因\") from e`"
                "(user_bff.common), 确属合理降级的在 ALLOWED 里登记并写明理由")
        elif n > ALLOWED[key][0]:
            problems.append(f"{key} 吞异常从 {ALLOWED[key][0]} 处增加到 {n} 处")
    for key, (n, _why) in sorted(ALLOWED.items()):
        got = actual.get(key, 0)
        if got < n:
            problems.append(f"{key} 已从 {n} 处降到 {got} 处, 请把 ALLOWED 计数改成 {got}(只减不增)")
    assert not problems, "\n".join(problems)
