'账户销毁/重置必须同步清影子行'
from __future__ import annotations

import json
import threading
import time

import pytest

from app.services import control_store as cs
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _reset_conn():
    """control_store 的连接缓存按 data_dir 隔离, 但仍是进程内共享缓存,
    不按 tmp_path 重置会跨测试串 DB —— 同 test_control_store 的既有 fixture。"""
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


def test_smoke_account_leaves_no_orphan(tmp_path):
    """复刻 /api/paper/smoke_test 全流程: 跑完影子库必须不留痕。"""
    real = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_real")
    real.buy("600000", 10.0, 1000, source_action_id="r1")
    assert cs.consistency_report(tmp_path)["all_match"] is True


    smoke = PaperAccount(str(tmp_path), account_id="smoke_abc123", admission=False)
    assert smoke.buy("900001", 10.0, 100, "SMOKE")["status"] == "ok"
    smoke.destroy()

    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is True, \
        f"冒烟账户留下影子孤儿 → 切读永远开不了。mismatch={rep['mismatch']}"
    assert "smoke_abc123" not in rep["accounts"]


def test_reset_clears_shadow_rows(tmp_path):
    """重置账户 = 文件清空, 影子也必须清 —— 否则 file=0 / db=N 永久不一致。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_rs")
    acc.buy("600000", 10.0, 1000, source_action_id="s1")
    acc.buy("600001", 10.0, 1000, source_action_id="s2")
    assert cs.consistency_report(tmp_path)["all_match"] is True

    acc.reset()
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is True, f"重置后仍不一致: {rep['mismatch']}"
    assert rep["accounts"].get("model_rs", {"db": 0})["db"] == 0


def test_reset_is_atomic_against_concurrent_buy(tmp_path, monkeypatch):
    '② `reset()` 的「文件变更 + 影子替换」必须在**同一把账户锁内**一次做完'
    PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="acc1")
    c = cs.get_conn(tmp_path)

    def _slow(fn):
        def wrapper(*a, **k):
            time.sleep(0.4)
            return fn(*a, **k)
        return wrapper


    for name in ("purge_account", "replace_account_snapshot"):
        if hasattr(cs, name):
            monkeypatch.setattr(cs, name, _slow(getattr(cs, name)))

    a_reset = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="acc1")
    a_buy = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="acc1")
    t = threading.Thread(target=a_reset.reset)
    t.start()
    time.sleep(0.15)
    assert a_buy.buy("600519", 10.0, 100, name="并发单",
                     as_of="2026-08-01", allow_history=True)["status"] == "ok"
    t.join()

    fs = json.loads((tmp_path / "paper" / "acc1.json").read_text(encoding="utf-8"))
    row = c.execute("SELECT cash FROM accounts WHERE account_id='acc1'").fetchone()
    npos = c.execute("SELECT COUNT(*) FROM positions WHERE account_id='acc1'").fetchone()[0]
    ntr = c.execute("SELECT COUNT(*) FROM trades WHERE account_id='acc1'").fetchone()[0]
    assert row is not None, "reset 后账户行整个没了"
    assert row[0] == pytest.approx(fs["cash"]), \
        f"现金分叉: 文件 {fs['cash']} vs 影子 {row[0]}"
    assert (npos, ntr) == (len(fs["positions"]), len(fs["trades"])), \
        f"持仓/成交分叉: 文件({len(fs['positions'])},{len(fs['trades'])}) vs 影子({npos},{ntr})"
    assert cs.consistency_report(tmp_path)["all_match"] is True


def test_reset_keeps_account_row_present(tmp_path):
    """重置后账户**仍然存在**(只是空的) —— 影子里必须留一行空账户, 不能整个消失。

    (与 destroy 不同: 那里文件真的没了, 影子也就该没有。)
    """
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_rk")
    acc.buy("600000", 10.0, 1000, source_action_id="rk1")
    acc.reset()
    c = cs.get_conn(tmp_path)
    row = c.execute("SELECT cash, initial_cash FROM accounts"
                    " WHERE account_id='model_rk'").fetchone()
    assert row == (100_000.0, 100_000.0), "重置后影子账户行缺失/金额不对"
    assert c.execute("SELECT COUNT(*) FROM trades"
                     " WHERE account_id='model_rk'").fetchone()[0] == 0
    assert cs.consistency_report(tmp_path)["all_match"] is True


def test_destroy_removes_account_row_too(tmp_path):
    """destroy 语义不同: 文件真的没了, 影子三张表都该没 —— 别把它改坏。"""
    smoke = PaperAccount(str(tmp_path), account_id="smoke_zz", admission=False)
    smoke.buy("900001", 10.0, 100, "SMOKE")
    smoke.destroy()
    c = cs.get_conn(tmp_path)
    for tbl in ("trades", "positions", "accounts"):
        n = c.execute(f"SELECT COUNT(*) FROM {tbl}"
                      " WHERE account_id='smoke_zz'").fetchone()[0]
        assert n == 0, f"destroy 后 {tbl} 仍留着 {n} 行"


def test_reset_starts_a_new_equity_generation(tmp_path):
    '重置后**旧世代**权益曲线不得再参与回撤计算'
    from app.services import equity_snapshot as eq
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_eq")
    eq.record(tmp_path, "model_eq", cash=100_000.0, market_value=0.0,
              initial=100_000.0, as_of="2026-07-28")
    eq.record(tmp_path, "model_eq", cash=0.0, market_value=200_000.0,
              initial=100_000.0, as_of="2026-07-29")
    assert eq.drawdown(eq.load(tmp_path, "model_eq")) == 0.0

    acc.reset()

    eq.record(tmp_path, "model_eq", cash=100_000.0, market_value=0.0,
              initial=100_000.0, as_of="2026-07-30")
    dd = eq.drawdown(eq.load(tmp_path, "model_eq"))
    assert dd == 0.0, f"跨世代假回撤 {dd:.1%}(旧世代 20 万的峰值还挂在曲线上)"
    assert [r["date"] for r in eq.load(tmp_path, "model_eq")] == ["2026-07-30"], \
        "重置后曲线应从重置点重新开始, 旧世代的点必须清掉"


def test_destroy_removes_equity_curve(tmp_path):
    """destroy 语义是"文件真的没了" —— 逐日权益曲线也该没。"""
    from app.services import equity_snapshot as eq
    smoke = PaperAccount(str(tmp_path), account_id="smoke_eq", admission=False)
    smoke.buy("900001", 10.0, 100, "SMOKE")
    eq.record(tmp_path, "smoke_eq", cash=99_000.0, market_value=1_000.0,
              initial=100_000.0, as_of="2026-07-29")
    assert (tmp_path / "equity" / "smoke_eq.jsonl").exists()

    smoke.destroy()
    assert not (tmp_path / "equity" / "smoke_eq.jsonl").exists(), \
        "destroy 后权益曲线还在 → 下次同名账户会接上死人的曲线"
    assert eq.load(tmp_path, "smoke_eq") == []


def _account_named_files(data_dir, account_id: str) -> list[str]:
    'data_dir 全树里所有**路径中带 account_id** 的文件(相对路径, 供棘轮用例断言)'
    from pathlib import Path
    return sorted(rel for rel in
                  (str(p.relative_to(data_dir)).replace("\\", "/")
                   for p in Path(data_dir).rglob("*") if p.is_file())
                  if account_id in rel)


def test_no_account_named_artifact_survives_destroy(tmp_path):
    '⚙️**棘轮**: destroy 之后 data_dir 全树不许再留下任何以 account_id 命名的文件'
    from app.services import equity_snapshot as eq
    smoke = PaperAccount(str(tmp_path), account_id="smoke_rt", admission=False)
    smoke.buy("900001", 10.0, 100, "SMOKE")
    eq.record(tmp_path, "smoke_rt", cash=99_000.0, market_value=1_000.0,
              initial=100_000.0, as_of="2026-07-29")
    assert _account_named_files(tmp_path, "smoke_rt"), "前置条件不成立: 压根没造出产物"

    smoke.destroy()
    left = _account_named_files(tmp_path, "smoke_rt")
    assert left == [], f"destroy 后仍留着账户级产物: {left}"


def test_reset_leaves_only_the_account_file(tmp_path):
    '⚙️棘轮(reset 侧): 重置后**除账户 JSON 本身**外, 不许留下别的账户级产物'
    from app.services import equity_snapshot as eq
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_rt")
    acc.buy("600000", 10.0, 1000, source_action_id="rt1")
    eq.record(tmp_path, "model_rt", cash=90_000.0, market_value=10_000.0,
              initial=100_000.0, as_of="2026-07-29")

    acc.reset()
    left = _account_named_files(tmp_path, "model_rt")
    assert left == ["paper/model_rt.json"], f"重置后仍留着旧世代产物: {left}"


def test_purge_account_is_scoped(tmp_path):
    """只清目标账户, 不能误伤别的账户。"""
    a = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_a")
    b = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_b")
    a.buy("600000", 10.0, 1000, source_action_id="a1")
    b.buy("600000", 10.0, 1000, source_action_id="b1")

    assert cs.purge_account(tmp_path, "model_a") == 1
    c = cs.get_conn(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM trades WHERE account_id='model_a'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM trades WHERE account_id='model_b'").fetchone()[0] == 1


def test_purge_survives_missing_db(tmp_path):
    """影子库不可用时清理不能抛异常(绝不阻断账户操作)。"""
    assert cs.purge_account(tmp_path / "nonexistent_dir_xyz", "whatever") == 0


def test_backfill_purges_preexisting_orphans(tmp_path):

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_ok")
    acc.buy("600000", 10.0, 1000, source_action_id="k1")
    c = cs.get_conn(tmp_path)

    for i in range(3):
        c.execute("INSERT INTO trades(account_id, trade_date, side, code, price, qty)"
                  " VALUES(?,'2026-07-2%d','BUY','900001',10.0,100)" % i,
                  (f"smoke_old{i}",))
    c.commit()
    assert cs.consistency_report(tmp_path)["all_match"] is False

    r = cs.backfill_from_files(tmp_path)
    assert r["backfilled"]["orphans_purged"] == 3
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is True, f"回填后仍有孤儿: {rep['mismatch']}"
    assert not any(k.startswith("smoke_old") for k in rep["accounts"])


def test_backfill_purges_state_only_orphans(tmp_path):
    '④ 孤儿枚举只从 trades 取 → **没有成交、只有现金/持仓**的孤儿永远清不掉'
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_ok")
    acc.buy("600000", 10.0, 1000, source_action_id="k1")
    c = cs.get_conn(tmp_path)
    c.execute("INSERT INTO accounts(account_id, cash, initial_cash)"
              " VALUES('ghost_cash', 50000.0, 50000.0)")
    c.execute("INSERT INTO positions(account_id, code, qty, available_qty, cost_amount,"
              " entry_date, name) VALUES('ghost_pos','600001',100,100,1000.0,"
              "'2026-07-01','幽灵')")
    c.commit()
    assert cs.consistency_report(tmp_path)["all_match"] is False

    cs.backfill_from_files(tmp_path)
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is True, f"无成交的孤儿没被清掉: {rep['mismatch']}"
    for tbl, aid in (("accounts", "ghost_cash"), ("positions", "ghost_pos")):
        assert c.execute(f"SELECT COUNT(*) FROM {tbl} WHERE account_id=?",
                         (aid,)).fetchone()[0] == 0

    assert c.execute("SELECT COUNT(*) FROM accounts"
                     " WHERE account_id='model_ok'").fetchone()[0] == 1


def test_backfill_skips_state_only_purge_when_paper_dir_missing(tmp_path):
    """④ 的护栏也要覆盖新枚举源: paper 目录整个为空时**跳过**孤儿清理。

    否则把"目录没挂载"当成"所有账户都被销毁了", 清孤儿=清空全表。
    """
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_z")
    acc.buy("600000", 10.0, 1000, source_action_id="z1")
    import shutil
    shutil.rmtree(tmp_path / "paper")

    cs.backfill_from_files(tmp_path)
    c = cs.get_conn(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1, "目录缺失时清空了账户表"
    assert c.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 1, "目录缺失时清空了持仓表"


def test_backfill_never_purges_corrupt_account(tmp_path):
    '⚠️ 损坏 ≠ 不存在'
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_x")
    acc.buy("600000", 10.0, 1000, source_action_id="x1")
    p = tmp_path / "paper" / "model_x.json"
    p.rename(p.with_suffix(".json.corrupt"))

    r = cs.backfill_from_files(tmp_path)
    assert r["backfilled"]["orphans_purged"] == 0, "损坏账户的影子数据被误删了"
    c = cs.get_conn(tmp_path)
    assert c.execute(
        "SELECT COUNT(*) FROM trades WHERE account_id='model_x'").fetchone()[0] == 1


def test_backfill_skips_purge_when_paper_dir_missing(tmp_path):
    """paper 目录整个不见(挂载没起来/路径传错)绝不是"所有账户都被销毁了" ——
    此时清孤儿 = 清空全表, 宁可不清。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_y")
    acc.buy("600000", 10.0, 1000, source_action_id="y1")
    import shutil
    shutil.rmtree(tmp_path / "paper")

    r = cs.backfill_from_files(tmp_path)
    assert r["backfilled"]["orphans_purged"] == 0, "目录缺失时清空了全表"
    c = cs.get_conn(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1


def test_backfill_keeps_real_accounts(tmp_path):
    """清孤儿不能误伤文件侧存在的账户。"""
    for aid in ("model_a", "model_b"):
        a = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=aid)
        a.buy("600000", 10.0, 1000, source_action_id=f"{aid}_1")
    r = cs.backfill_from_files(tmp_path)
    assert r["backfilled"]["orphans_purged"] == 0 and r["backfilled"]["trades"] == 2
    assert cs.consistency_report(tmp_path)["all_match"] is True


def test_orphan_still_detected_when_not_cleaned(tmp_path):
    """反向: 真正的孤儿(不是账户生命周期产生的)仍必须被巡检抓到。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_k")
    acc.buy("600000", 10.0, 1000, source_action_id="k1")
    c = cs.get_conn(tmp_path)
    c.execute("INSERT INTO trades(account_id, trade_date, side, code, price, qty)"
              " VALUES('acc_GHOST','2026-07-29','BUY','600001',5.0,100)")
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is False and "acc_GHOST" in rep["accounts"]
