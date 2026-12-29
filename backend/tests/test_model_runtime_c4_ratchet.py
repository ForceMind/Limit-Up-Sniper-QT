from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"


def _iter_modules():
    for p in sorted(APP.rglob("*.py")):
        try:
            yield p.relative_to(APP).as_posix(), ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:      # pragma: no cover
            continue


def _callers(func_name: str) -> dict[str, list[int]]:
    """全仓扫 `func_name(...)` 的调用点(含 `mod.func_name(...)`)。定义本身不是 Call。"""
    hits: dict[str, list[int]] = {}
    for rel, tree in _iter_modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            called = (f.id if isinstance(f, ast.Name)
                      else f.attr if isinstance(f, ast.Attribute) else "")
            if called == func_name:
                hits.setdefault(rel, []).append(node.lineno)
    return hits


def _class_attr(cls: ast.ClassDef, name: str) -> tuple[bool, str | None]:
    """类体里有没有声明 `name`, 以及它的字面量值(只声明不赋值 → (True, None))。"""
    for st in cls.body:
        if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) \
                and st.target.id == name:
            v = st.value
            return True, v.value if isinstance(v, ast.Constant) else None
        if isinstance(st, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in st.targets):
            v = st.value
            return True, v.value if isinstance(v, ast.Constant) else None
    return False, None


def _route_classes() -> dict[str, ast.ClassDef]:
    '所有 `ModelRoute` 实现 + 协议本身'
    out: dict[str, ast.ClassDef] = {}
    for rel, tree in _iter_modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _class_attr(node, "uses_daily_marker")[0]:
                out[f"{rel}::{node.name}"] = node
    return out


NONE_PREFIX = "none:"


KNOWN_ROUTES = {
    "services/model_runtime.py::ModelRoute",
    "services/model_runner.py::DailyRoute",
    "services/bar_nn_live.py::ExternalRebalanceRoute",
}


def test_route_scan_is_not_an_empty_shell():
    """0) 防空转: 扫不到 Route 的话, 本文件所有断言都会无害地通过。"""
    missing = KNOWN_ROUTES - set(_route_classes())
    assert not missing, (
        f"这些已知的 ModelRoute 没被扫到: {missing} —— 要么被挪走/改名了(那就更新 "
        "KNOWN_ROUTES), 要么判别符 `uses_daily_marker` 失效了(那本文件就是空转的)。")


def test_every_route_declares_decision_audit():
    '新写的 Route 什么都不做 → 红'
    missing = [k for k, cls in _route_classes().items()
               if not _class_attr(cls, "decision_audit")[0]]
    assert not missing, (
        f"这些 ModelRoute 没有声明 decision_audit: {missing}。\n"
        "每条执行路径必须表态: 写审计就填 \"<模块>.<函数>\", 不写就填 \"none: 理由\"。\n"
        "runtime 不代写决策日志 —— 它在出口只看得见成交, 而审计的信息量在拒单依据里"
        "(Phase C4 定案, 见 services/decision_log.py 模块头)。")


def _declared_writers() -> dict[str, str]:
    """Route → 它声明的审计写入方(只含真的写审计的那些)。"""
    out = {}
    for k, cls in _route_classes().items():
        _, val = _class_attr(cls, "decision_audit")
        if isinstance(val, str) and not val.startswith(NONE_PREFIX):
            out[k] = val
    return out


def test_declared_audit_writers_exist_in_source():
    """声明"写在 X.y" 就必须真有其事 —— 光写个字符串不算数。

    没有这条, `decision_audit` 就退化成一句无人核对的注释, 与"改注释绕过测试"同类。
    """
    bad = {}
    for route, writer in _declared_writers().items():
        mod = writer.split(".")[0]
        src_path = APP / "services" / f"{mod}.py"
        if not src_path.exists():
            bad[route] = f"声明的模块 {mod}.py 不存在"
            continue
        if "log_decision(" not in src_path.read_text(encoding="utf-8"):
            bad[route] = f"{mod}.py 里没有 log_decision( 调用"
    assert not bad, f"decision_audit 声明与源码对不上: {bad}"


def test_routes_that_skip_audit_state_a_reason():
    '不写审计的 Route 必须给出理由(与 `skip_follow_delivery` 同一惯例)'
    thin = {}
    for k, cls in _route_classes().items():
        _, val = _class_attr(cls, "decision_audit")
        if isinstance(val, str) and val.startswith(NONE_PREFIX):
            reason = val[len(NONE_PREFIX):].strip()
            if len(reason) < 10:
                thin[k] = val
    assert not thin, (
        f"这些 Route 声明不写决策审计却没给理由: {thin}。"
        "理由是给 review 看的 —— 不写理由的豁免与「忘了接」在结果上没有区别。")


def test_audit_writers_match_the_wiring_table_and_the_source():
    '② 三者互锁: 源码里写审计的模块 == Route 声明的写入方 == 接线表 wired=True'
    from app.services import model_runtime_view as mv


    callers = _callers("log_decision")
    provider_helper = "services/intraday_signal.py"
    helper_tree = ast.parse((APP / provider_helper).read_text(encoding="utf-8"))
    helper = next(node for node in helper_tree.body
                  if isinstance(node, ast.FunctionDef) and node.name == "_log_dec")
    helper_calls = callers.pop(provider_helper, [])
    assert len(helper_calls) == 1
    assert helper.lineno <= helper_calls[0] <= helper.end_lineno
    assert not _callers(helper.name), "该工具只接受显式模型提供方调用"
    in_source = {rel.split("/")[-1][:-3] for rel in callers
                 if not rel.endswith("decision_log.py")}
    declared = {w.split(".")[0] for w in _declared_writers().values()}
    wired = {m for m, w in mv._AUDIT_WIRING_EVIDENCE.items() if w}

    assert in_source == declared, (
        f"写决策审计的模块 {sorted(in_source)} 与 Route 声明的 {sorted(declared)} 对不上。\n"
        "新加了审计写入点就让对应的 Route 声明它; 撤掉了就把声明改成 \"none: 理由\"。")
    assert declared == wired, (
        f"Route 声明的审计写入方 {sorted(declared)} 与 model_runtime_view 的接线表 "
        f"{sorted(wired)} 对不上 —— 只读查询面的 audit_status 三态就是按那张表报的, "
        "表过期 = 接口在撒谎。")


OUTBOX_WRITERS = {
    "services/model_runtime.py": "RuntimeLedger._place —— 新动作的唯一产生点"
                                 "(账本成交与 outbox 动作在这里成对发生)",


    "services/follow_engine.py": "rebuild_outbox 崩溃自愈: 从账本补建缺失动作, 不下单",
}


def test_outbox_writes_only_from_the_ledger_and_the_repair_path():
    '绕过 RuntimeLedger 直接写 outbox = 造出账本里没有的**孤儿动作**'
    offenders = {f: lines for f, lines in _callers("record_action").items()
                 if f not in OUTBOX_WRITERS}
    assert not offenders, (
        f"这些模块绕过 RuntimeLedger 直接往 outbox 写动作: {offenders}。\n"
        "下单请走 ledger.buy/sell(账本成交 + outbox 动作成对发生); 确有例外则加进"
        "OUTBOX_WRITERS 并在 review 里说明为什么它可以写一条账本里没有的动作。")


def test_outbox_writer_whitelist_only_shrinks():
    """白名单条目必须**仍在**调用 —— 挪走了忘删就红(白名单只能变短)。"""
    callers = _callers("record_action")
    stale = [f for f in OUTBOX_WRITERS if f not in callers]
    assert not stale, f"白名单条目已不再写 outbox, 请删掉: {stale}"


EQUITY_WRITE_FUNCS = {"record", "snapshot_all_models"}


EQUITY_WRITERS = {
    "jobs/daily_pipeline.py": "_equity_snapshot_job: 每交易日 16:20 盘后落一条(收盘价估值)。"
                              "C4 定案不进 ModelRuntime —— 它按交易日发生不按运行发生, "
                              "理由见 services/equity_snapshot.py 模块头",
}


def _equity_writers() -> dict[str, list[str]]:
    """谁引用了权益快照的**写**函数(import 或 `equity_snapshot.record(...)`)。"""
    hits: dict[str, list[str]] = {}
    for rel, tree in _iter_modules():
        if rel.endswith("equity_snapshot.py"):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith(
                    "equity_snapshot"):
                for a in node.names:
                    if a.name in EQUITY_WRITE_FUNCS:
                        hits.setdefault(rel, []).append(a.name)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in EQUITY_WRITE_FUNCS
                    and isinstance(node.func.value, ast.Name)
                    and "equity_snapshot" in node.func.value.id):
                hits.setdefault(rel, []).append(node.func.attr)
    return hits


def test_equity_snapshot_is_written_only_by_the_after_close_job():
    '权益快照留在盘后 job 里'
    offenders = {f: fn for f, fn in _equity_writers().items() if f not in EQUITY_WRITERS}
    assert not offenders, (
        f"这些模块在交易/运行路径上写权益快照: {offenders}。\n"
        "权益快照是**盘后每交易日一次**的观测产物(见 services/equity_snapshot.py "
        "模块头的 C4 定案); 要新增写入点必须在 review 里说明它为什么不污染曲线点频。")


def test_equity_writer_whitelist_only_shrinks():
    """盘后 job 必须**仍在**落快照 —— 没人写了曲线就断了, 回撤会静默退回旧口径。"""
    writers = _equity_writers()
    stale = [f for f in EQUITY_WRITERS if f not in writers]
    assert not stale, (
        f"白名单里的写入点已经不落权益快照了: {stale}。"
        "曲线一断, live_metrics 的回撤会静默退回按已实现盈亏算的阶梯口径。")
