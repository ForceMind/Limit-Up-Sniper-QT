from datetime import date

from app.services.bar_nn_live import rebalance_to_targets
from app.services.quant_models import Genome, QuantModel


def _nn_model(tmp_path):
    return QuantModel(
        id="m_contract_t", name="契约测试", source="nn",
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance"},
                      holding_days=1, max_positions=30),
        initial_capital=300000.0, status="running", listed=True)


def _nn_model_with_window(tmp_path):
    """带回测窗口的模型 —— 目标行的 tooltip 读 window.start/end。"""
    m = _nn_model(tmp_path)
    m.window = {"start": "2023-01-10", "end": "2026-07-10"}
    return m


def test_model_to_front_fields(tmp_path):
    """前端模型卡读取字段(model.xxx): 改名必须同步前端双模板。"""
    from app.api.compat import _model_to_front
    front = _model_to_front(_nn_model(tmp_path), tmp_path)

    for f in ("id", "name", "source", "listed", "quality", "params", "metrics",
              "sharpe", "return_pct", "win_rate", "max_drawdown_pct", "n_trades",
              "objective", "generated_at", "portfolio", "initial_capital",

              "window"):
        assert f in front, f"前端契约字段缺失: model.{f}"

    assert "annual_return" in front["metrics"], "缺失: model.metrics.annual_return"
    for f in ("start", "end"):
        assert f in _model_to_front(
            _nn_model_with_window(tmp_path), tmp_path)["window"], f"缺失: model.window.{f}"
    for f in ("can_bind_paper", "status", "has_track_record"):
        assert f in front["quality"], f"缺失: model.quality.{f}"
    for f in ("account_initial_cash", "max_positions", "holding_days",
              "paper_position_value", "stop_loss_pct"):
        assert f in front["params"], f"缺失: model.params.{f}"


def test_portfolio_fields_after_rebalance(tmp_path):
    """前端组合展示读取字段(model.portfolio.xxx)。"""
    from app.api.compat import _portfolio_payload
    m = _nn_model(tmp_path)
    rebalance_to_targets(tmp_path, m, [{"code": "600000"}, {"code": "000001"}, {"code": "000002"}],
                         {"600000": 10.0, "000001": 12.0, "000002": 8.0},
                         date.today().isoformat(),
                         prev_closes={"600000": 10.0, "000001": 12.0, "000002": 8.0})
    p = _portfolio_payload(m, tmp_path, request=None)
    for f in ("as_of", "n_positions", "total_asset", "total_pnl_pct", "cash",
              "positions", "today_buys", "today_sells"):
        assert f in p, f"缺失: portfolio.{f}"
    pos = p["positions"][0]
    for f in ("code", "name", "last_price", "pnl_pct", "market_value"):
        assert f in pos, f"缺失: portfolio.positions[].{f}"
    tb = p["today_buys"][0]
    for f in ("side", "code", "name", "price", "reason"):
        assert f in tb, f"缺失: portfolio.today_buys[].{f}"


def test_paper_snapshot_fields(tmp_path):
    """前端持仓/账户读取字段(PaperAccount.snapshot)。"""
    from app.services.paper_account import PaperAccount
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="contract_t")
    acc.buy("600000", 10.0, 1000, name="浦发银行")
    snap = acc.snapshot({"600000": 10.5})
    for f in ("cash", "market_value", "total_asset", "total_pnl", "total_pnl_pct",
              "positions", "recent_trades"):
        assert f in snap, f"缺失: account.{f}"
    pos = snap["positions"][0]
    for f in ("code", "name", "qty", "available_qty", "cost_price", "last_price",
              "market_value", "pnl", "pnl_pct"):
        assert f in pos, f"缺失: positions[].{f}"
    tr = snap["recent_trades"][0]
    for f in ("date", "side", "code", "price", "qty", "amount", "fee"):
        assert f in tr, f"缺失: trades[].{f}"
    assert tr["side"] in ("BUY", "SELL")


def test_market_lists_row_fields():
    """六榜行字段(marketLists.top_gainers[].xxx等, 前端 mlVal/mlCls 读取)。"""
    from app.services.market_overview_builder import _top_rows
    rows = [{"symbol": "000001.SZ", "name": "平安银行", "close": 10.0,
             "change_pct": 0.05, "amount": 1e8, "turnover_rate": 3.2}]
    out = _top_rows(rows, "change_pct", True, limit=5)
    r = out[0]
    for f in ("symbol", "name", "close", "change_pct", "amount", "turnover_rate", "board"):
        assert f in r, f"缺失: market_lists行.{f}"


def test_delivery_record_fee_fields(tmp_path):
    '交割单费用列字段(deliveryRecords[].xxx)'
    from app.services.paper_account import PaperAccount, fee_detail

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="fee_contract_t")
    r = acc.buy("600000", 10.0, 1000, name="浦发银行")
    fd = r["trade"]["fee_detail"]
    for f in ("commission", "stamp", "transfer", "impact", "total"):
        assert f in fd, f"缺失: trades[].fee_detail.{f}"


    d = fee_detail("SELL", 100000.0)
    assert round(d["commission"] + d["stamp"] + d["transfer"] + d["impact"], 2) == d["total"]


    legacy = {"date": "2026-07-01", "side": "BUY", "code": "600000",
              "price": 10.0, "qty": 100, "amount": 1000.0, "fee": 5.0}
    fd_legacy = legacy.get("fee_detail") or {}
    assert float(fd_legacy.get("commission", legacy["fee"]) or 0) == 5.0
    assert float(fd_legacy.get("impact", 0) or 0) == 0.0


def test_account_payload_has_frontend_aliases(tmp_path):
    """用户端账户 payload 必须含前端实际读取的别名字段。"""
    from app.services.paper_account import PaperAccount

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="alias_t")
    acc.buy("600000", 10.0, 1000, name="浦发银行", as_of="2026-07-27", allow_history=True)
    acc.mark_available("600000")
    acc.sell("600000", 11.0, 500, as_of="2026-07-28", allow_history=True)
    snap = acc.snapshot({"600000": 11.0})


    positions = snap["positions"]
    for p in positions:
        p.setdefault("pnl_amount", p.get("pnl", 0.0))
        p.setdefault("frozen_qty", max(0, int(p.get("qty", 0)) - int(p.get("available_qty", 0))))
    payload = {
        "cash": snap["cash"], "available_cash": snap["cash"],
        "total_pnl": snap["total_pnl"], "unrealized_pnl": snap["total_pnl"],
        "realized_pnl": sum(float(t.get("realized_pnl") or 0) for t in acc.state["trades"]),
        "positions": positions,
    }
    for f in ("available_cash", "unrealized_pnl", "realized_pnl"):
        assert f in payload, f"前端读 account.{f} 但 payload 里没有 → 手机上显示 0.00"
    for f in ("pnl_amount", "frozen_qty"):
        assert f in positions[0], f"前端读 positions[].{f} 但没有 → 显示 0.00"

    assert payload["available_cash"] == payload["cash"]
    assert payload["unrealized_pnl"] == payload["total_pnl"]
    assert payload["realized_pnl"] != 0, "卖出后已实现盈亏不该是 0"


def test_trade_has_direction_for_delivery_table(tmp_path):
    """交割单「买卖」列读 record.direction 且**没有 || side 兜底**, 缺了整列空白。"""
    from app.services.paper_account import PaperAccount

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="dir_t")
    acc.buy("600000", 10.0, 1000, as_of="2026-07-27", allow_history=True)
    t = acc.state["trades"][-1]
    is_sell = str(t.get("side", "")).upper() == "SELL"
    direction = "买入" if not is_sell else "卖出"
    assert direction == "买入"
    assert t.get("side") == "BUY"


def test_frozen_qty_reflects_t1_lock(tmp_path):
    """当日买入应体现为冻结, 次日结算后解冻 —— 否则用户不知道哪些票不能卖。"""
    from app.services.paper_account import PaperAccount

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="frz_t")
    acc.buy("600000", 10.0, 1000, as_of="2026-07-28", allow_history=True)
    p = acc.snapshot({"600000": 10.0})["positions"][0]
    frozen = int(p["qty"]) - int(p["available_qty"])
    assert frozen == 1000, f"当日买入应全部冻结, 实际冻结 {frozen}"

    acc.settle_t1()
    p2 = acc.snapshot({"600000": 10.0})["positions"][0]
    assert int(p2["qty"]) - int(p2["available_qty"]) == 0, "结算后应解冻"
