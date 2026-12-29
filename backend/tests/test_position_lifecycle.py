from __future__ import annotations

from app.services.position_lifecycle import build_closed_positions


def _t(date, side, code, qty, price, *, time="", name="测试股", reason="",
       realized_pnl=0.0, fee=1.0):
    amount = round(qty * price, 2)
    return {"date": date, "time": time, "side": side, "code": code, "name": name,
            "qty": qty, "price": price, "amount": amount, "total_fee": fee,
            "realized_pnl": realized_pnl, "reason": reason}


def test_batch_entry_single_exit_closes_as_one_cycle():
    """分批建仓(两笔买) + 一次性清仓(一笔卖光) —— 逐笔FIFO会误判成"仍持有",
    按持仓生命周期必须正确收口成一条已清仓记录。"""
    trades = [
        _t("2026-07-01", "BUY", "600000", 500, 10.0, time="09:31:00", reason="首次建仓信号"),
        _t("2026-07-02", "BUY", "600000", 500, 10.5, time="09:31:00", reason="加仓信号"),
        _t("2026-07-05", "SELL", "600000", 1000, 11.0, time="14:57:00",
           reason="到期清仓", realized_pnl=487.5),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 1
    c = closed[0]
    assert c["code"] == "600000"
    assert c["entry_date"] == "2026-07-01" and c["entry_time"] == "09:31:00"
    assert c["exit_date"] == "2026-07-05" and c["exit_time"] == "14:57:00"
    assert c["buy_count"] == 2 and c["sell_count"] == 1
    assert c["total_buy_amount"] == 500 * 10.0 + 500 * 10.5
    assert c["total_sell_amount"] == 1000 * 11.0
    assert c["net_pnl"] == 487.5
    assert c["entry_reason"] == "首次建仓信号"
    assert c["exit_reason"] == "到期清仓"


def test_partial_sell_does_not_close_cycle():
    """只减仓不归零 —— 不算清仓, 不进已清仓列表(仍在持有中)。"""
    trades = [
        _t("2026-07-01", "BUY", "600001", 1000, 10.0),
        _t("2026-07-03", "SELL", "600001", 300, 10.5),
    ]
    assert build_closed_positions(trades) == []


def test_batch_partial_sells_then_final_sell_closes_once():
    """多次分批减仓, 最后一笔才归零 —— 只收口一条, 覆盖全部买卖笔数。"""
    trades = [
        _t("2026-07-01", "BUY", "600002", 900, 10.0),
        _t("2026-07-02", "SELL", "600002", 300, 10.2, realized_pnl=60.0),
        _t("2026-07-03", "SELL", "600002", 300, 10.4, realized_pnl=120.0),
        _t("2026-07-04", "SELL", "600002", 300, 10.6, realized_pnl=180.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 1
    c = closed[0]
    assert c["sell_count"] == 3
    assert c["net_pnl"] == 360.0
    assert c["exit_date"] == "2026-07-04"


def test_two_independent_cycles_same_code():
    """同一代码先清仓一次、再重新建仓清仓一次 —— 必须产出两条独立记录, 不串成一条。"""
    trades = [
        _t("2026-07-01", "BUY", "600003", 500, 10.0),
        _t("2026-07-02", "SELL", "600003", 500, 10.5, realized_pnl=250.0),
        _t("2026-07-10", "BUY", "600003", 800, 9.0),
        _t("2026-07-12", "SELL", "600003", 800, 8.5, realized_pnl=-400.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 2

    assert closed[0]["exit_date"] == "2026-07-12" and closed[0]["net_pnl"] == -400.0
    assert closed[1]["exit_date"] == "2026-07-02" and closed[1]["net_pnl"] == 250.0


def test_open_position_excluded_and_no_side_effect_on_dirty_qty():
    """仍持仓的代码不出现在已清仓里; 脏数据导致卖超(qty转负)不污染后续同代码周期。"""
    trades = [
        _t("2026-07-01", "BUY", "600004", 100, 10.0),
        _t("2026-07-02", "SELL", "600004", 150, 10.0, realized_pnl=0.0),
        _t("2026-07-03", "BUY", "600004", 200, 9.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 1
    assert closed[0]["exit_date"] == "2026-07-02"


def test_truncated_window_sell_without_any_buy_is_skipped():
    """喂入的成交窗口(400笔上限)把建仓那笔切在外面时, 只剩 SELL 的"半条"周期
    宁缺毋滥不收口(entry_date/total_buy_amount 算出来会是错的半条记录)。"""
    trades = [
        _t("2026-07-01", "SELL", "600006", 100, 10.0, realized_pnl=50.0),
    ]
    assert build_closed_positions(trades) == []


def test_manual_trade_without_reason_stays_empty_not_fabricated():
    """手动交易本无 reason 字段 —— 忠实留空, 不编造决策依据。"""
    trades = [
        _t("2026-07-01", "BUY", "600005", 100, 10.0, reason=""),
        _t("2026-07-02", "SELL", "600005", 100, 10.0, reason=""),
    ]
    c = build_closed_positions(trades)[0]
    assert c["entry_reason"] == "" and c["exit_reason"] == ""


def test_holding_days_counts_trading_days_not_calendar_days():

    trades = [
        _t("2026-07-03", "BUY", "600007", 100, 10.0),
        _t("2026-07-06", "SELL", "600007", 100, 10.0, realized_pnl=0.0),
    ]
    c = build_closed_positions(trades)[0]
    assert c["holding_days"] == 2


def test_trades_detail_exposed_for_daily_breakdown():

    trades = [
        _t("2026-07-01", "BUY", "600008", 500, 10.0, time="09:31:00"),
        _t("2026-07-02", "BUY", "600008", 500, 10.5, time="09:31:00"),
        _t("2026-07-03", "SELL", "600008", 1000, 11.0, time="14:57:00", realized_pnl=487.5),
    ]
    c = build_closed_positions(trades)[0]
    assert len(c["trades"]) == 3
    assert [t["side"] for t in c["trades"]] == ["BUY", "BUY", "SELL"]
    assert c["trades"][2]["date"] == "2026-07-03" and c["trades"][2]["amount"] == 11000.0


def test_dirty_entry_date_does_not_crash_whole_aggregation():
    """entry_date 是脏数据(旧版本遗留的"0000"): 这一条 holding_days=None,
    但记录本身(买卖金额/盈亏/明细)照常聚合出来, 不因为一个字段解析失败而整体丢失。"""
    trades = [
        _t("0000", "BUY", "600009", 100, 10.0),
        _t("2026-07-06", "SELL", "600009", 100, 11.0, realized_pnl=100.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 1, "不能因为日期解析失败就整条记录消失"
    c = closed[0]
    assert c["holding_days"] is None, "算不出就该如实标None, 不能编一个0天"
    assert c["net_pnl"] == 100.0, "其余字段(净盈亏等)不受这一个字段影响"
    assert c["entry_date"] == "0000"


def test_dirty_exit_date_does_not_crash_whole_aggregation():
    trades = [
        _t("2026-07-03", "BUY", "600010", 100, 10.0),
        _t("9999-99-99", "SELL", "600010", 100, 11.0, realized_pnl=100.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 1
    assert closed[0]["holding_days"] is None


def test_one_dirty_cycle_does_not_affect_other_clean_cycles():
    """多条清仓记录混在一起时, 一条脏数据不该拖累其它干净记录的正常聚合。"""
    trades = [
        _t("0000", "BUY", "600011", 100, 10.0),
        _t("2026-07-06", "SELL", "600011", 100, 11.0, realized_pnl=100.0),
        _t("2026-07-03", "BUY", "600012", 200, 5.0),
        _t("2026-07-06", "SELL", "600012", 200, 6.0, realized_pnl=200.0),
    ]
    closed = build_closed_positions(trades)
    assert len(closed) == 2
    by_code = {c["code"]: c for c in closed}
    assert by_code["600011"]["holding_days"] is None
    assert by_code["600012"]["holding_days"] == 2, "正常记录不受脏兄弟记录连累"
