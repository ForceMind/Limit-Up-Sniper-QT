'账户成交的读切换接线'
from __future__ import annotations

import pytest

from app.services import control_store as cs
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _reset_conn():
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


@pytest.fixture
def prefs(monkeypatch):
    store: dict = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    return store


def _acc_with_trades(tmp_path):
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_rt")
    acc.buy("600000", 10.0, 1000, name="浦发", as_of="2026-07-28", source_action_id="t1", allow_history=True)
    acc.mark_available("600000")
    acc.sell("600000", 11.0, 1000, as_of="2026-07-29", source_action_id="t2", allow_history=True)
    return acc


def test_falls_back_to_file_when_switch_off(tmp_path, prefs):
    """未切读: 走文件(默认路径不能因为这次接线而改变行为)。"""
    acc = _acc_with_trades(tmp_path)
    assert cs.read_enabled(tmp_path) is False
    rows = cs.account_trades(tmp_path, acc)
    assert len(rows) == 2 and rows is not acc.state["trades"]


def test_reads_from_shadow_after_switch(tmp_path, prefs):
    """切读后: 展示路径真的从影子库取数(否则观察期毫无意义)。"""
    acc = _acc_with_trades(tmp_path)
    prefs["control_read_from_db"] = True
    assert cs.read_enabled(tmp_path) is True

    rows = cs.account_trades(tmp_path, acc)
    assert len(rows) == 2
    assert [r["side"] for r in rows] == ["BUY", "SELL"], "顺序须按写入序(ORDER BY id)"
    assert rows[1]["realized_pnl"] is not None


def test_shadow_roundtrip_preserves_display_fields(tmp_path, prefs):
    """切读后前端要显示的字段一个都不能丢(费用明细/成交时刻走 meta 往返)。"""
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_rd")
    acc.buy("600000", 10.0, 1000, name="浦发", as_of="2026-07-29", at_time="11:08:00", allow_history=True)
    file_rec = acc.state["trades"][0]
    prefs["control_read_from_db"] = True
    db_rec = cs.account_trades(tmp_path, acc)[0]
    for k in ("date", "side", "code", "name", "price", "qty", "amount", "fee"):
        assert db_rec[k] == file_rec[k], f"字段 {k} 往返丢失/失真"
    assert db_rec.get("time") == "11:08:00", "成交时刻(前端显示买卖时间点)丢失"
    assert db_rec.get("fee_detail", {}).get("impact") == file_rec["fee_detail"]["impact"], \
        "费用明细里的冲击成本丢失(移动端交割卡片要显示)"


def test_db_failure_falls_back_to_file(tmp_path, prefs):
    """影子库读失败必须回落文件, 绝不能让交割单变空白。"""
    acc = _acc_with_trades(tmp_path)
    prefs["control_read_from_db"] = True
    cs.get_conn(tmp_path).close()
    rows = cs.account_trades(tmp_path, acc)
    assert len(rows) == 2, "读影子失败时应回落文件, 而不是返回空"


def test_transactional_state_stays_file_authoritative(tmp_path, prefs):
    '**边界钉死**: 切读只影响展示读, 现金/持仓与买卖仍以文件为真源'
    acc = _acc_with_trades(tmp_path)
    prefs["control_read_from_db"] = True
    cash_before = acc.state["cash"]

    acc2 = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_rt")
    assert acc2.state["cash"] == cash_before, "现金必须仍来自账户文件"

    cs.shadow_trade(tmp_path, "model_rt", {"date": "2026-07-29", "side": "BUY",
                                           "code": "600001", "price": 5.0, "qty": 100})
    acc3 = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_rt")
    assert len(acc3.state["trades"]) == 2, "PaperAccount.state 必须仍是文件内容"
    assert len(cs.account_trades(tmp_path, acc3)) == 3, "展示读走影子库"
