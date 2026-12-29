"""Concurrency and accounting checks for target-based paper rebalancing."""
from __future__ import annotations

import threading
from datetime import date

from app.services.bar_nn_live import rebalance_to_targets
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel

N_THREADS = 8
AS_OF = date.today().isoformat()
CAP = 200_000.0
TARGETS = [{"code": "600001"}, {"code": "600003"}, {"code": "600005"}]
PRICES = {"600001": 10.0, "600003": 12.0, "600005": 8.0}


def _model(mid: str) -> QuantModel:
    return QuantModel(
        id=mid, name=mid, source="test",
        genome=Genome(strategy_id="test_external",
                      params={"engine": "external_rebalance"},
                      holding_days=5, max_positions=3),
        initial_capital=CAP, status="running")


def _run_concurrently(fn, n: int = N_THREADS) -> list:
    """n 个线程在同一 barrier 后同时进入 fn —— 尽量把窗口撞开。"""
    barrier = threading.Barrier(n)
    out: list = []
    lock = threading.Lock()

    def _worker():
        barrier.wait()
        try:
            r = fn()
        except Exception as e:
            r = e
        with lock:
            out.append(r)

    ts = [threading.Thread(target=_worker) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out


def test_concurrent_rebalance_no_double_buy(tmp_path):
    """8 线程同时调仓: 每只目标只许建仓一次(双倍建仓回归)。"""
    m = _model("m_c3_conc")
    results = _run_concurrently(
        lambda: rebalance_to_targets(tmp_path, m, TARGETS, PRICES, AS_OF, exposure=1.0,
                                     prev_closes=PRICES))

    errs = [r for r in results if isinstance(r, Exception)]
    assert not errs, f"并发下抛异常: {errs}"

    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    buys = [t for t in acc.state["trades"] if t["side"] == "BUY"]
    assert len(buys) == 3, (
        f"3 只目标应各成交 1 笔(共 3), 实际 {len(buys)} 笔 —— 调仓未被 run-lock 串行化, "
        f"账本成交: "
        f"{[(t['code'], t['qty']) for t in buys]}")

    assert sum(r["bought"] for r in results) == 3, \
        f"各线程 bought 之和应为 3, 实际 {[r['bought'] for r in results]}"


    for t in buys:
        pos = acc.state["positions"].get(t["code"])
        assert pos and pos["qty"] == t["qty"], \
            f"{t['code']} 持仓 {pos and pos['qty']} 与唯一那笔买单 {t['qty']} 不符(叠加了?)"


    outbox = (tmp_path / "model_actions" / f"{m.id}.jsonl").read_text(encoding="utf-8")
    n_lines = sum(1 for ln in outbox.splitlines() if ln.strip())
    assert n_lines == 3, f"outbox 应只有 3 条动作, 实际 {n_lines}"


    spent = sum(t["amount"] + t["fee"] for t in buys)
    assert abs(acc.state["cash"] - (CAP - spent)) < 0.01, \
        "现金扣减与账本成交对不上(有笔成交没进账本?)"

    mv = sum(int(p["qty"]) * PRICES[c] for c, p in acc.state["positions"].items())
    assert mv <= CAP * 1.02, f"并发双倍建仓! 市值 {mv} > 资金档 {CAP}"


def test_concurrent_rebalance_no_double_sell(tmp_path):
    '8 线程同时把目标清空: 同一持仓只许卖一次(卖出侧的对称回归)'
    m = _model("m_c3_conc_sell")

    rebalance_to_targets(tmp_path, m, TARGETS, PRICES, AS_OF, exposure=1.0,
                         prev_closes=PRICES)
    acc0 = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    for code in list(acc0.state["positions"]):
        acc0.mark_available(code)
    n_pos = len(acc0.state["positions"])
    assert n_pos == 3, f"前置建仓应有 3 个持仓, 实际 {n_pos}"

    results = _run_concurrently(
        lambda: rebalance_to_targets(tmp_path, m, [], PRICES, AS_OF, exposure=1.0,
                                     prev_closes=PRICES))
    errs = [r for r in results if isinstance(r, Exception)]
    assert not errs, f"并发下抛异常: {errs}"

    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    sells = [t for t in acc.state["trades"] if t["side"] == "SELL"]
    assert len(sells) == 3, f"3 个持仓应各卖 1 笔(共 3), 实际 {len(sells)} 笔"
    assert not acc.state["positions"], "应已清仓"
    assert sum(r["sold"] for r in results) == 3, \
        f"各线程 sold 之和应为 3, 实际 {[r['sold'] for r in results]}"

    outbox = (tmp_path / "model_actions" / f"{m.id}.jsonl").read_text(encoding="utf-8")
    n_sell_lines = sum(1 for ln in outbox.splitlines()
                       if ln.strip() and '"side": "SELL"' in ln)
    assert n_sell_lines == 3, (
        f"outbox 卖出动作应只有 3 条, 实际 {n_sell_lines} —— 跟随者会被投递多笔卖出")


def test_rebalance_shares_run_lock_with_daily_path(tmp_path):
    from app.services import bar_nn_live, model_runtime

    m = _model("m_c3_lock")
    rebalance_to_targets(tmp_path, m, TARGETS, PRICES, AS_OF, exposure=1.0,
                         prev_closes=PRICES)
    assert m.id in model_runtime._RUN_LOCKS, \
        "调仓没走 runtime 的 run-lock —— 与日线/盘中不再互斥"
    assert not hasattr(bar_nn_live, "_REB_LOCKS"), \
        "bar_nn_live 还留着自己的锁注册表 —— 两套锁 = 两条路径各锁各的, 等于没锁"


def test_submitted_suffix_does_not_duplicate_bare_holding(tmp_path):
    m = _model("m_target_alias")
    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    assert acc.buy("600001", 10.0, 1000)["status"] == "ok"
    acc.mark_available("600001")

    result = rebalance_to_targets(
        tmp_path, m, [{"code": "600001.SH"}, {"code": "600001"}], {"600001": 10.0}, AS_OF,
        prev_closes={"600001.SH": 10.0},
    )

    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    assert result["sold"] == 0 and result["bought"] == 1
    assert set(acc.state["positions"]) == {"600001"}
    assert acc.state["positions"]["600001"]["qty"] > 1000


def test_bare_target_matches_legacy_holding_and_preserves_halt(tmp_path):
    m = _model("m_legacy_alias")
    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    assert acc.buy("600001.SH", 10.0, 1000)["status"] == "ok"
    acc.mark_available("600001.SH")

    result = rebalance_to_targets(
        tmp_path, m, [{"code": "600001"}], {"600001": 10.0}, AS_OF,
        untradable={"600001.SH"}, prev_closes={"600001": 10.0},
    )
    assert result["held_codes"] == ["600001.SH"]
    assert result["sold"] == 0 and result["bought"] == 0 and result["skips"]

    result = rebalance_to_targets(
        tmp_path, m, [{"code": "600001"}], {"600001": 10.0}, AS_OF,
        prev_closes={"600001": 10.0},
    )
    acc = PaperAccount(tmp_path, initial_cash=CAP, account_id=f"model_{m.id}")
    assert result["sold"] == 0 and result["bought"] == 1
    assert set(acc.state["positions"]) == {"600001.SH"}
    assert acc.state["positions"]["600001.SH"]["qty"] > 1000
