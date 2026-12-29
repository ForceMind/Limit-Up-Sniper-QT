from __future__ import annotations

from app.services.paper_account import PaperAccount


def test_full_trade_count_beyond_20(tmp_path):
    """账户有 >20 笔成交时, 完整统计应 >20(snapshot.recent_trades 会截断到20)。"""
    acc = PaperAccount(str(tmp_path), initial_cash=10_000_000.0, account_id="model_x")
    for i in range(30):
        acc.buy(f"{600000+i:06d}", 10.0, 100, name=f"s{i}", as_of="2026-07-15", allow_history=True)


    snap = acc.snapshot({})
    assert len(snap["recent_trades"]) == 20, "snapshot 确实截断到20(这正是旧bug的源)"


    all_trades = acc.state.get("trades", [])
    assert len(all_trades) == 30
    today = "2026-07-15"
    today_n = sum(1 for t in all_trades if str(t.get("date", "")) == today)
    assert today_n == 30, "今日成交数应是完整30, 非被截断的20"
