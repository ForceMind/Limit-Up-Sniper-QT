'账户状态(现金+持仓)影子双写'
from __future__ import annotations

import json

import pytest

from app.services import control_store
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _reset_conn():

    control_store.reset_connections_for_tests()
    control_store._enabled = {}
    yield
    control_store.reset_connections_for_tests()


def _rows(data_dir):
    c = control_store.get_conn(data_dir)
    assert c is not None
    acc = {r[0]: (r[1], r[2]) for r in c.execute(
        "SELECT account_id, cash, initial_cash FROM accounts").fetchall()}
    pos = {(r[0], r[1]): (r[2], r[3], r[4]) for r in c.execute(
        "SELECT account_id, code, qty, available_qty, cost_amount FROM positions").fetchall()}
    return acc, pos


def test_buy_dual_writes_cash_and_position(tmp_path):
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    r = a.buy("600519", 10.0, 1000, name="测试股", as_of="2026-07-31", allow_history=True)
    assert r["status"] == "ok", r

    acc, pos = _rows(tmp_path)
    assert "acc1" in acc, "买入后账户没被影子写"
    assert acc["acc1"][1] == pytest.approx(100_000.0)
    assert acc["acc1"][0] < 100_000.0
    assert acc["acc1"][0] == pytest.approx(a.state["cash"])
    assert ("acc1", "600519") in pos
    assert pos[("acc1", "600519")][0] == 1000


def test_available_qty_mirrors_t_plus_one(tmp_path):
    """⚠️当日买入 available_qty 必须是 0 —— 少镜像这一列, 切读后会违反 T+1。"""
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, as_of="2026-07-31", allow_history=True)
    _acc, pos = _rows(tmp_path)
    qty, avail, _cost = pos[("acc1", "600519")]
    assert qty == 1000
    assert avail == 0, "当日买入的可卖量应为 0(T+1)"
    assert avail == int(a.state["positions"]["600519"]["available_qty"])

    a.mark_available("600519")
    a._save()
    _acc, pos = _rows(tmp_path)
    assert pos[("acc1", "600519")][1] == 1000, "结算后可卖量没同步"


def test_sell_all_removes_position_row(tmp_path):
    """清仓要真的消失 —— 增量更新会留下幽灵持仓。"""
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, as_of="2026-07-31", allow_history=True)
    a.mark_available("600519")
    r = a.sell("600519", 11.0, 1000, as_of="2026-08-01", allow_history=True)
    assert r["status"] == "ok", r
    _acc, pos = _rows(tmp_path)
    assert ("acc1", "600519") not in pos, "清仓后影子库仍留着持仓行"


def test_shadow_failure_does_not_break_trading(tmp_path, monkeypatch):
    'fail-open: 影子写炸了也不能让交易失败(它只是迁移用的副本)'
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    assert a.buy("600519", 10.0, 1000, name="基线仓", as_of="2026-07-31", allow_history=True)["status"] == "ok"
    acc0, pos0 = _rows(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("db down")
    monkeypatch.setattr(control_store, "shadow_account_state", boom)
    assert a.buy("600000", 10.0, 100, name="浦发", as_of="2026-07-31", allow_history=True)["status"] == "ok"
    assert a.state["positions"]["600000"]["qty"] == 100
    acc1, pos1 = _rows(tmp_path)
    assert (acc1, pos1) == (acc0, pos0), "影子写失败后库里出现了半成品"


def test_failed_state_shadow_leaves_no_half_written_rows(tmp_path):
    '① 影子写中途失败 → 库里绝不能留 staged 半成品'
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, name="基线仓", as_of="2026-07-31", allow_history=True)
    acc0, pos0 = _rows(tmp_path)
    assert len(pos0) == 1


    bad = {"cash": 123.0, "initial_cash": 100_000.0,
           "positions": {"600519": {"qty": "不是数字", "available_qty": 0}}}
    assert control_store.shadow_account_state(tmp_path, "acc1", bad) is False


    control_store.shadow_trade(tmp_path, "other_acc", {
        "date": "2026-07-31", "side": "BUY", "code": "600000", "price": 1.0, "qty": 100})

    acc1, pos1 = _rows(tmp_path)
    assert acc1["acc1"] == acc0["acc1"], "失败的现金写入被无关 commit 提交了"
    assert pos1 == pos0, "失败的持仓写入(DELETE)被无关 commit 提交了"
    assert control_store.consistency_report(tmp_path)["account_state"]["match"] is True


@pytest.mark.parametrize("sql, why", [
    ("UPDATE accounts SET initial_cash = initial_cash + 1 WHERE account_id='acc1'",
     "initial_cash 是重置基准与收益率分母"),
    ("UPDATE positions SET entry_date = '1999-01-01' WHERE account_id='acc1'",
     "entry_date 参与 T+1 语义"),
    ("UPDATE positions SET name = '张冠李戴' WHERE account_id='acc1'",
     "name 是前端展示口径"),
])
def test_account_state_fingerprint_covers_all_persisted_fields(tmp_path, sql, why):
    '③ 逐字段隔离: 篡改这三个字段, 原巡检 account_state.match 仍是 True(假绿)'
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, name="测试股", as_of="2026-07-31", allow_history=True)
    assert control_store.consistency_report(tmp_path)["account_state"]["match"] is True

    c = control_store.get_conn(tmp_path)
    c.execute(sql)
    c.commit()
    rep = control_store.consistency_report(tmp_path)
    assert rep["account_state"]["match"] is False, f"篡改未被发现({why})"
    assert "account_state" in rep["mismatch"] and rep["all_match"] is False


def test_consistency_report_covers_account_state(tmp_path):
    """新表必须进巡检 —— 否则它悄悄漂移而 all_match 依旧绿。"""
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, as_of="2026-07-31", allow_history=True)
    rep = control_store.consistency_report(tmp_path)
    assert "account_state" in rep, "巡检没覆盖账户状态表"
    assert rep["account_state"]["match"] is True


    c = control_store.get_conn(tmp_path)
    c.execute("UPDATE positions SET qty = qty + 100 WHERE account_id='acc1'")
    c.commit()
    rep2 = control_store.consistency_report(tmp_path)
    assert rep2["account_state"]["match"] is False
    assert "account_state" in rep2["mismatch"]
    assert rep2["all_match"] is False


def test_read_account_state_gated_by_switch(tmp_path):
    """未切读时读接口返回 None(调用方回落文件) —— 双写是切读的前置, 不是切读本身。"""
    a = PaperAccount(tmp_path, initial_cash=100_000.0, account_id="acc1")
    a.buy("600519", 10.0, 1000, as_of="2026-07-31", allow_history=True)
    assert control_store.read_account_state(tmp_path, "acc1") is None


def test_backfill_covers_existing_accounts(tmp_path):
    """存量账户(文件已存在但影子库没有)要能被回填补上。"""
    paper = tmp_path / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    (paper / "old_acc.json").write_text(json.dumps({
        "cash": 5000.0, "initial_cash": 10000.0,
        "positions": {"000001": {"qty": 200, "available_qty": 200,
                                 "cost_amount": 4800.0, "entry_date": "2026-07-01"}},
        "trades": [],
    }, ensure_ascii=False), encoding="utf-8")
    res = control_store.backfill_from_files(tmp_path)
    assert res["backfilled"]["account_state"] >= 1
    acc, pos = _rows(tmp_path)
    assert acc["old_acc"][0] == pytest.approx(5000.0)
    assert pos[("old_acc", "000001")][:2] == (200, 200)
