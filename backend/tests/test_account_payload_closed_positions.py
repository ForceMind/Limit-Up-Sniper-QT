from __future__ import annotations

import json
import types

from app.services.model_runner import _follows_path, record_action
from app.services.paper_account import PaperAccount


def _fake_request(tmp_path, username=""):
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=str(tmp_path)))
    state = types.SimpleNamespace(repo=repo, frontend_username=username)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state), state=state)


def test_manual_account_closed_positions_no_fabricated_reason(tmp_path):
    from app.api.user_bff import common as compat

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="account")
    acc.buy("600000", 10.0, 1000, name="浦发银行", as_of="2026-07-27", allow_history=True)
    acc.mark_available("600000")
    acc.sell("600000", 11.0, 1000, as_of="2026-07-28", allow_history=True)

    payload = compat._account_payload(_fake_request(tmp_path, username=""))
    closed = payload["closed_positions"]
    assert len(closed) == 1
    c = closed[0]
    assert c["code"] == "600000"
    assert c["entry_date"] == "2026-07-27" and c["exit_date"] == "2026-07-28"
    assert c["entry_reason"] == "" and c["exit_reason"] == "", "手动交易没有决策依据, 不该编造"

    assert all("reason" in t for t in payload["trades"])


def test_followed_account_reason_joins_from_model_outbox(tmp_path, monkeypatch):
    from app.api.user_bff import common as compat

    model_id = "m_test_reason"
    account_id = f"model_{model_id}"
    follows_path = _follows_path(tmp_path)
    follows_path.write_text(
        json.dumps({"alice": {"model_id": model_id, "account_id": account_id}}),
        encoding="utf-8")

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=account_id)
    buy_res = acc.buy("600000", 10.0, 1000, name="浦发银行", as_of="2026-07-27",
                       source_action_id="aid-buy-1", allow_history=True)
    assert buy_res["status"] == "ok"
    record_action(str(tmp_path), model_id,
                  {"action_id": "aid-buy-1", "date": "2026-07-27", "side": "BUY",
                   "code": "600000", "reason": "利好新闻×温和放量×低位"})
    acc.mark_available("600000")
    sell_res = acc.sell("600000", 11.0, 1000, as_of="2026-07-28",
                        source_action_id="aid-sell-1", allow_history=True)
    assert sell_res["status"] == "ok"
    record_action(str(tmp_path), model_id,
                  {"action_id": "aid-sell-1", "date": "2026-07-28", "side": "SELL",
                   "code": "600000", "reason": "次日开盘止盈"})

    payload = compat._account_payload(_fake_request(tmp_path, username="alice"))
    buy_trade = next(t for t in payload["trades"] if t["side"] == "BUY")
    sell_trade = next(t for t in payload["trades"] if t["side"] == "SELL")
    assert buy_trade["reason"] == "利好新闻×温和放量×低位"
    assert sell_trade["reason"] == "次日开盘止盈"

    closed = payload["closed_positions"]
    assert len(closed) == 1
    assert closed[0]["entry_reason"] == "利好新闻×温和放量×低位"
    assert closed[0]["exit_reason"] == "次日开盘止盈"


def _raw_trade(date, side, code, qty, price, *, name="测试股"):
    """直接构造账本原始成交记录(不经 buy/sell 校验), 字段对齐 PaperAccount.buy/sell
    实际落盘的 rec 结构(见 paper_account.py), 供批量灌数据模拟超长账本。"""
    amount = round(qty * price, 2)
    rec = {"date": date, "side": side, "code": code, "name": name,
           "price": price, "qty": qty, "amount": amount, "fee": 0.0,
           "fee_detail": {"total": 0.0, "commission": 0.0}}
    if side == "SELL":
        rec["realized_pnl"] = 0.0
    return rec


def test_closed_positions_not_truncated_by_400_trade_display_window(tmp_path):

    from app.api.user_bff import common as compat

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="account")
    trades = [_raw_trade("2026-01-01", "BUY", "600020", 100, 10.0, name="老仓票")]
    for i in range(200):
        d = f"2026-01-{(i % 28) + 2:02d}"
        trades.append(_raw_trade(d, "BUY", "600099", 100, 5.0, name="填充票"))
        trades.append(_raw_trade(d, "SELL", "600099", 100, 5.0, name="填充票"))
    trades.append(_raw_trade("2026-08-01", "SELL", "600020", 100, 12.0, name="老仓票"))
    assert len(trades) == 402
    acc.state["trades"] = trades
    acc._save()

    payload = compat._account_payload(_fake_request(tmp_path, username=""))
    assert payload["trades_truncated"] is True, "本用例前提: 确实触发了400笔展示截断"
    assert not any(t["code"] == "600020" and t["side"] == "BUY" for t in payload["trades"]), \
        "本用例前提: 600020 的建仓笔确实被展示窗口挤出去了"

    closed = payload["closed_positions"]
    codes = [c["code"] for c in closed]
    assert "600020" in codes, (
        "closed_positions 必须吃全量账本(而非400笔展示窗口), 否则建仓笔被截断在外的"
        "持仓周期会被 build_closed_positions 的'宁缺毋滥'防御整条丢弃")
    c600020 = next(c for c in closed if c["code"] == "600020")
    assert c600020["entry_date"] == "2026-01-01"
    assert c600020["exit_date"] == "2026-08-01"
    assert c600020["buy_count"] == 1 and c600020["sell_count"] == 1
