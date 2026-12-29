'账户成交(trades)读取路径棘轮'
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


CANONICAL = "services/control_store.py::account_trades"


LEGIT: dict[str, str] = {

    "services/paper_account.py::PaperAccount.buy":
        "账本本体: 事务内按 source_action_id 查重(幂等) + 追加成交记录",
    "services/paper_account.py::PaperAccount.sell":
        "账本本体: 同 buy, 事务内查重 + 追加",
    "services/paper_account.py::PaperAccount.snapshot":
        "账本本体的快照出口(近期成交已在此处接排除逻辑, 是 model_account 等多个 API 的共同底层)",
    "api/remote/tasks/ops.py::limit_fill_audit":
        "涨停成交审计(2026-09-08 WP4): 判据是**原始成交价 vs 原始日线前收**, 走展示"
        "口径过滤掉任何一笔都会让审计漏报 —— 它存在的理由正是外部拼凑口径不可靠",
    "services/follow_engine.py::_already_delivered":
        "跟随投递前置幂等查重(2026-09-07): 与 PaperAccount.buy/sell 内部同一种"
        "source_action_id 查重, 只是提前到现金/仓位/T+1检查之前调用, 必须看未过滤真相",


    "services/control_store.py::account_trades":
        "**名义唯一入口自身**: 切读关闭/影子库异常时回落读账户文件, 这一行就是回落分支",
    "services/control_store.py::backfill_from_files":
        "影子库回填: 持账户锁读文件真源逐笔灌 DB, 过滤任何一笔都会让一致性巡检永久报不一致",
    "services/control_store.py::consistency_report":
        "文件 vs 影子库双向逐笔比对, 判据就是原始成交指纹, 按展示口径过滤等于自欺",
    "services/control_store.py::replace_account_snapshot":
        "写入侧: 把整份 state 重灌影子库(清表+逐笔 INSERT), 不是读取路径",


    "services/follow_engine.py::deliver_pending_actions":
        "跟随投递按**账本索引**定序并推进消费游标, 少一笔就整体错位、历史动作会被重放",
    "services/follow_engine.py::rebuild_outbox":
        "崩溃自愈: 账本是事实源, 从它补建缺失的 outbox 动作, 必须看未过滤真相",
    "services/model_runner.py::follow_model":
        "跟随起点游标 = 当前账本长度(len), 展示口径过滤会让新跟随者重放历史动作",


    "services/model_runner.py::_last_buy_date":
        "算持有天数用的最后买入日(择时/止损判据), 走展示口径会把真实持仓算错",
    "services/model_runtime_view.py::_replay_trades":
        "现金回放对账: 终值必须与账户 cash 对得上才输出暴露, 过滤掉任何一笔自校验必然失败",


    "services/suspended_sell_restore.py::_derive":
        "停牌误卖冲正: 从原始流水反推冲正参数并交叉校验, 要看的正是被展示层排除的那笔误卖",
    "services/suspended_sell_restore.py::restore_suspended_sells":
        "写入侧: 冲正记录追加进账本(与 buy/sell 同序, 落盘后再影子写)",
}


DEBT: dict[str, str] = {
    "api/models.py::model_accounts":
        "后台模型列表的 n_trades_total/today_trades 统计(第9个消费点)",
    "api/models.py::model_actions":
        "后台交割单/动作列表的冲正排除(第2个消费点)",
    "api/models.py::model_closed_positions":
        "已清仓页签: 取正序原始账本喂 build_closed_positions",
    "api/models.py::model_detail":
        "运行收益曲线按日累计已实现盈亏(第3个消费点, owner 直接指出过的那条曲线)",

    "api/user_bff/account.py::_drop_reversed_actions":
        "用户端首页「模型操作记录」—— 与后台 model_actions 同一份底层数据、不同路由,"
        "前 7 轮修复全部漏掉它, 是这次收口的直接导火索",
    "api/qtadmin.py::cash_flow":
        "后台资金流水: 形态③(直接 json.loads 账户文件), 全文件此前未接入任何控制面",
    "services/live_metrics.py::compute":
        "单模型实盘指标(胜率/笔数/首末成交): 形态③, 直读 paper/model_*.json",
    "services/model_reflection.py::reflect":
        "模型复盘统计(win_rate/最大亏损, lessons 文案会把代码打印出来)",
}

ALLOWED: dict[str, str] = {**LEGIT, **DEBT}


DEBT_BASELINE = 8


def _is_trades_read(node: ast.AST) -> str:
    '判断单个节点是不是"读 trades 这个键"'
    if (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "trades"):
        return "get"
    if (isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == "trades"
            and isinstance(node.ctx, ast.Load)):
        return "subscript"
    return ""


def _collect(node: ast.AST, scope: str, out: dict[str, list[tuple[int, str]]]) -> None:
    """按**函数**归集命中点(见模块 docstring 的粒度说明)。scope 为限定名前缀。"""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _collect(child, f"{scope}.{child.name}" if scope else child.name, out)
            continue
        shape = _is_trades_read(child)
        if shape:
            out.setdefault(scope or "<module>", []).append((child.lineno, shape))
        _collect(child, scope, out)


def _trades_read_sites() -> dict[str, list[tuple[int, str]]]:
    """全仓扫 `backend/app/`(不含 tests), 返回 {"路径::函数": [(行号, 形态), ...]}。"""
    sites: dict[str, list[tuple[int, str]]] = {}
    for py in sorted(APP.rglob("*.py")):
        rel = py.relative_to(APP).as_posix()
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except SyntaxError:                       # pragma: no cover
            continue
        per_file: dict[str, list[tuple[int, str]]] = {}
        _collect(tree, "", per_file)
        for fn, hits in per_file.items():
            sites[f"{rel}::{fn}"] = sorted(hits)
    return sites


def test_no_new_trades_read_paths():
    """① 除白名单外, 谁都不许自己读账户成交表 —— 新写的消费点什么都不做就被拦。"""
    sites = _trades_read_sites()
    offenders = {k: v for k, v in sites.items() if k not in ALLOWED}
    assert not offenders, (
        "回归校验失败，请检查上方断言")


def test_whitelist_only_shrinks():
    '② 白名单里的条目必须**仍在**读'
    sites = _trades_read_sites()
    stale = sorted(k for k in ALLOWED if k not in sites)
    assert not stale, (
        f"这些白名单条目已经不再直接读账户成交表, 请删掉登记: {stale}\n"
        "白名单只能变短 —— DEBT 那半边就是阶段1 的进度条。\n"
        "(函数被改名/挪窝也会触发这条: 那就改键名, 别直接删。)")


def test_debt_only_shrinks():
    '③ 技术债计数只减不增'
    assert len(DEBT) <= DEBT_BASELINE, (
        f"待迁移的展示层读取点从 {DEBT_BASELINE} 涨到了 {len(DEBT)} —— 阶段1 是要把它清零, "
        "不是往里加。新开的读取点应该先被 ① 拦住。")
    assert not (set(LEGIT) & set(DEBT)), (
        f"同一个函数同时登记在 LEGIT 和 DEBT: {sorted(set(LEGIT) & set(DEBT))}, 分类必须唯一。")


def test_canonical_entry_is_real():
    '④ 收口的另一半: 名义入口 `account_trades` 确实存在且确实在读账户(不是空壳)'
    sites = _trades_read_sites()
    assert CANONICAL in sites, (
        f"{CANONICAL} 不再读账户成交表 —— 唯一读取入口被删/改名/掏空了, "
        "那阶段1 的迁移目的地就不存在了。")


def test_detector_recognizes_both_shapes():
    '⑤ 自检 A: 扫描器本身没退化'
    src = (
        "def f(acc, state, n):\n"
        "    a = acc.state.get('trades', [])\n"
        "    b = acc.state['trades']\n"
        "    c = state.get('trades')\n"
        "    n['trades'] += 1\n"
        "    d = {'trades': []}\n"
        "    e = acc.state.get('positions', {})\n"
        "    return a, b, c, d, e\n"
    )
    out: dict[str, list[tuple[int, str]]] = {}
    _collect(ast.parse(src), "", out)
    got = sorted(out.get("f", []))
    assert got == [(2, "get"), (3, "subscript"), (4, "get")], (
        f"检测器行为变了: {got}。期望恰好认出 .get('trades') / ['trades'] 取值 / 别名 .get, "
        "且不把计数器自增、字典字面量、其它键算进来。检测器一旦退化, 上面所有断言都会假绿。")


def test_scan_is_not_empty_and_matches_whitelist_size():

    sites = _trades_read_sites()
    assert sites, (
        f"扫描结果为空 —— 扫描器坏了(APP={APP}, 存在={APP.exists()})。"
        "空集会让 ① 永远通过, 这是本仓见过的最典型假棘轮。")
    assert len(sites) == len(ALLOWED), (
        f"命中 {len(sites)} 个函数, 白名单 {len(ALLOWED)} 条 —— 两者必须精确相等。"
        f"\n多出来的: {sorted(set(sites) - set(ALLOWED))}"
        f"\n少掉的:   {sorted(set(ALLOWED) - set(sites))}")
    shapes = {shape for hits in sites.values() for _ln, shape in hits}
    assert shapes == {"get", "subscript"}, (
        f"真实代码里只扫到形态 {shapes} —— 另一个分支已经没有活样本在盯了, "
        "它悄悄坏掉不会有任何测试变红。请确认扫描器两个分支都还有效。")
