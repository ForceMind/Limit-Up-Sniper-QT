from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

from app.api.compat import _account_payload
from app.services.paper_account import PaperAccount


def _shim_request(data_dir):
    app = SimpleNamespace(state=SimpleNamespace(repo=SimpleNamespace(
        store=SimpleNamespace(data_dir=data_dir))))
    return SimpleNamespace(app=app, state=SimpleNamespace(frontend_username=""),
                           query_params={})


def test_unrealized_pnl_excludes_past_realized_gains(tmp_path):

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0)
    acc.buy("600000", 10.0, 1000, name="测试股")
    acc.state["positions"]["600000"]["available_qty"] = 1000
    acc._save()
    acc.sell("600000", 20.0, 1000)
    assert acc.state["positions"] == {}, "测试前提: 应已清仓"

    body = _account_payload(_shim_request(str(tmp_path)))
    assert body["unrealized_pnl"] == 0.0, (
        f"空仓状态下浮动盈亏不是0, 说明混进了已实现的部分: {body['unrealized_pnl']}")
    assert body["total_pnl"] > 9000, "total_pnl 应仍反映已实现的历史盈利(这个字段没错)"


def test_unrealized_pnl_matches_open_position_mark_to_market(tmp_path):
    """持仓浮盈必须等于当前持仓逐笔 pnl 之和, 不多不少。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0)
    acc.buy("600000", 10.0, 1000, name="A股")
    acc.buy("000001", 20.0, 500, name="B股")

    req = _shim_request(str(tmp_path))
    import app.api.user_bff.common as compat_mod
    orig = compat_mod._last_prices
    compat_mod._last_prices = lambda r, codes: {"600000": 12.0, "000001": 18.0}
    try:
        body = _account_payload(req)
    finally:
        compat_mod._last_prices = orig

    expected = sum(p["pnl"] for p in body["positions"])
    assert body["unrealized_pnl"] == expected


    assert body["unrealized_pnl"] > 500.0


def test_realized_pnl_sums_full_history_not_truncated_400(tmp_path):
    """超过400笔成交时, realized_pnl 汇总不能只算最近400笔(会漏计更早的)。"""
    acc = PaperAccount(str(tmp_path), initial_cash=10_000_000.0)

    trades = []
    for i in range(450):
        trades.append({
            "date": date(2026, 1, 1).isoformat(), "side": "SELL", "code": "600000",
            "name": "测试股", "price": 10.0, "qty": 100,
            "amount": 1000.0, "fee": 0.0, "realized_pnl": 1.0,
            "time": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
        })
    acc.state["trades"] = trades
    acc._save()

    body = _account_payload(_shim_request(str(tmp_path)))
    assert body["realized_pnl"] == 450.0, (
        f"realized_pnl 应汇总全部450笔(每笔1元), 实际 {body['realized_pnl']} —— "
        "很可能只汇总了最近400笔(截断的展示切片), 漏计了最早的50笔")


def test_realized_pnl_reads_all_trades_not_the_truncated_slice():
    """源码棘轮: 防止以后有人重构时又把汇总口径接回截断切片。"""
    import inspect
    src = inspect.getsource(_account_payload)
    idx_realized = src.index("_realized_total = round(sum(")
    line = src[idx_realized:src.index("\n", idx_realized)]
    assert "raw_trades" not in line, "realized_pnl 又汇总截断切片(raw_trades)了"
    assert "_all_trades" in line, "realized_pnl 没有汇总全量成交(_all_trades)"
