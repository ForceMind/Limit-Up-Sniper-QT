from __future__ import annotations

import ast
import pathlib

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def _calls_in(fn: ast.AST) -> set[str]:
    return {getattr(n.func, "id", "") or getattr(n.func, "attr", "")
            for n in ast.walk(fn) if isinstance(n, ast.Call)}


def _functions(py: pathlib.Path):
    tree = ast.parse(py.read_text(encoding="utf-8"))
    return tree, [f for f in ast.walk(tree)
                  if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]


def test_news_archive_readers_also_read_delta():
    '② 读 news.parquet 的函数必须同时读 news_delta.parquet(或走 load_news)'
    offenders = []
    for py in APP.rglob("*.py"):
        src = py.read_text(encoding="utf-8")
        if "news.parquet" not in src:
            continue
        _tree, funcs = _functions(py)
        for fn in funcs:
            lits = {n.value for n in ast.walk(fn)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            if "news.parquet" not in lits:
                continue
            body = ast.get_source_segment(src, fn) or ""
            ok = ("news_delta.parquet" in lits
                  or "load_news" in _calls_in(fn)
                  or "compact" in body)
            if not ok:
                offenders.append(f"{py.relative_to(APP)}:{fn.lineno} {fn.name}")
    assert not offenders, (
        "这些函数只读 news 归档、漏掉 delta(静默陈旧): " + str(offenders))


def test_decision_log_readers_use_the_unified_file_list():
    '③ 决策流水: **自己决定读哪些文件**的函数必须走 log_files(归档+活跃)'
    py = APP / "services" / "decision_log.py"
    src = py.read_text(encoding="utf-8")
    _tree, funcs = _functions(py)
    offenders = []
    for fn in funcs:
        calls = _calls_in(fn)
        if "_path" not in calls:
            continue
        body = ast.get_source_segment(src, fn) or ""
        writes = (fn.name == "log_decision" or '"a"' in body or "'a'" in body)
        if writes:
            continue
        if "log_files" not in calls and "_archive_dir" not in calls:
            offenders.append(f"{fn.name}:{fn.lineno}")
    assert not offenders, (
        "这些读取方只看活跃文件、漏掉日切归档: " + str(offenders))


def test_paper_account_direct_file_reads_are_declared():

    known = {
        "api/models.py",
        "api/qtadmin.py",
        "api/user_bff/snapshot.py",
        "api/remote/tasks/ops.py",
        "services/model_runner.py",
        "services/model_runtime_view.py",
        "jobs/daily_pipeline.py",
        "services/qt_transfer.py",
        "services/paper_account.py",

        "services/live_metrics.py",
        "services/equity_snapshot.py",
        "services/quote_service.py",
        "services/control_store.py",
    }
    found = set()
    for py in APP.rglob("*.py"):
        src = py.read_text(encoding="utf-8")
        if '"paper"' in src and ".json" in src:
            found.add(py.relative_to(APP).as_posix())
    new = found - known
    assert not new, (
        "新增了直接读 paper/*.json 的地方。切 DOC_STORE_BACKEND=sqlite 后它们会静默"
        f"读到陈旧/空数据。请改走 PaperAccount/doc_store, 或登记进本清单: {sorted(new)}")

    assert found <= known


def test_ratchet_granularity_lesson_is_encoded():
    """把"棘轮要盯函数不是文件"这条教训本身钉在测试里(防再犯)。

    news_ai 的收口棘轮**必须**能识别 news_ai.py 内部的违规调用点 ——
    即它不能整文件豁免。这里检查它确实做了函数级判定。
    """
    t = (pathlib.Path(__file__).parent / "test_news_backlog_no_reanalyze.py"
         ).read_text(encoding="utf-8")
    assert "analyzed_ids" in t and "FunctionDef" in t, (
        "收口棘轮必须做函数级判定(2026-08-17 教训: 文件级豁免让 bug 藏在出口本体文件里)")
