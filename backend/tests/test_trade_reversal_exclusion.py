"""冲正交易的识别、聚合和接口回归，使用合成模拟账户。"""
from __future__ import annotations

import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import trade_reversal
from app.services.live_metrics import compute
from app.services.paper_account import PaperAccount
from app.services.position_lifecycle import build_closed_positions


_OPEN_DATE = "2026-03-09"
_REVERSED_DATE = "2026-03-11"
_REVERSAL_CODE = "600901"
_PLAN_CODE = "600902"
_EXAMPLE_SELL_ID = "sample-sell-0"
_PLAN_BUY_ID = "sample-buy-0"


def _buy(date, code, qty, price, *, source_action_id="", name="测试股", fee=1.0, time=""):
    amount = round(qty * price, 2)
    rec = {"date": date, "time": time, "side": "BUY", "code": code, "name": name,
           "qty": qty, "price": price, "amount": amount, "fee": fee, "total_fee": fee}
    if source_action_id:
        rec["source_action_id"] = source_action_id
    return rec


def _sell(date, code, qty, price, *, realized_pnl, source_action_id="", name="测试股",
          fee=1.0, time=""):
    amount = round(qty * price, 2)
    rec = {"date": date, "time": time, "side": "SELL", "code": code, "name": name,
           "qty": qty, "price": price, "amount": amount, "fee": fee, "total_fee": fee,
           "realized_pnl": realized_pnl}
    if source_action_id:
        rec["source_action_id"] = source_action_id
    return rec


def _reversal_buy(date, code, qty, cost_amount, *, sell_action_id, name="测试股"):
    """逐字段照抄 suspended_sell_restore._record() 的输出形状。"""
    return {
        "date": date, "side": "BUY", "code": code, "name": name,
        "price": round(cost_amount / qty, 4) if qty else 0.0,
        "qty": qty, "amount": round(cost_amount, 2), "fee": 0.0,
        "fee_detail": {"commission": 0.0, "stamp": 0.0, "transfer": 0.0,
                       "impact": 0.0, "total": 0.0},
        "source_action_id": "restore_" + sell_action_id,
        "reversal_of": sell_action_id,
        "reason": ("系统冲正: 撤销停牌误卖(标的停牌无法实际成交), 对应原SELL的"
                   f"source_action_id={sell_action_id}, 非真实市场交易"),
        "restored_at": f"{date}T15:00:00",
    }


def _reversal_pair_scenario():
    sell_id = "sell_action_1"
    buy = _buy(_OPEN_DATE, _REVERSAL_CODE, 1000, 8.0,
               source_action_id="orig_buy_1", fee=5.0)
    erroneous_sell = _sell(_REVERSED_DATE, _REVERSAL_CODE, 1000, 8.2,
                           realized_pnl=189.0, source_action_id=sell_id, fee=6.0)
    reversal = _reversal_buy(_REVERSED_DATE, _REVERSAL_CODE, 1000, 8005.0,
                             sell_action_id=sell_id)
    return [buy, erroneous_sell, reversal]


def _normal_cycle_scenario():
    """普通(无冲正标记)的完整 BUY→SELL 周期 —— 排除逻辑绝不能误伤它。"""
    return [
        _buy("2026-07-01", "600001", 1000, 10.0, source_action_id="n_buy_1"),
        _sell("2026-07-05", "600001", 1000, 11.0, realized_pnl=987.5,
              source_action_id="n_sell_1"),
    ]


def test_excluded_ids_covers_both_legs_of_the_pair():
    ids = trade_reversal.excluded_trade_ids(_reversal_pair_scenario())
    assert ids == {"sell_action_1", "restore_sell_action_1"}


def test_excluded_ids_empty_for_normal_cycle():
    assert trade_reversal.excluded_trade_ids(_normal_cycle_scenario()) == set()


def test_identification_uses_source_action_id_prefix_not_reason_or_reversal_of():
    '去掉 reason 文案和 reversal_of 字段, 排除照样生效'
    trades = _reversal_pair_scenario()
    for t in trades:
        t.pop("reason", None)
        t.pop("reversal_of", None)
    ids = trade_reversal.excluded_trade_ids(trades)
    assert ids == {"sell_action_1", "restore_sell_action_1"}


def test_exclude_reversed_filters_only_the_pair():
    remaining = trade_reversal.exclude_reversed(_reversal_pair_scenario())
    assert len(remaining) == 1
    assert remaining[0]["source_action_id"] == "orig_buy_1"


def test_exclude_reversed_is_noop_for_normal_cycle():
    trades = _normal_cycle_scenario()
    assert trade_reversal.exclude_reversed(trades) is trades, \
        "没有冲正记录时不该做无意义的复制"


def test_closed_positions_excludes_reversal_pair_shows_as_still_holding():
    closed = build_closed_positions(_reversal_pair_scenario())
    assert closed == [], "冲正配对排除后, 该票应视为仍持有中, 不该出现在已清仓列表"


def test_closed_positions_normal_cycle_unaffected():
    """反向测试: 没有冲正标记的正常周期依然正常收口成已清仓。"""
    closed = build_closed_positions(_normal_cycle_scenario())
    assert len(closed) == 1
    assert closed[0]["code"] == "600001" and closed[0]["net_pnl"] == 987.5


def test_closed_positions_reversal_pair_does_not_contaminate_other_code():
    """混在同一批 trades 里时, 排除不能误伤另一只票的正常清仓记录。"""
    closed = build_closed_positions(_reversal_pair_scenario() + _normal_cycle_scenario())
    assert len(closed) == 1
    assert closed[0]["code"] == "600001"


class _M:
    def __init__(self, mid="m_t", cap=100_000.0):
        self.id = mid
        self.initial_capital = cap


def _write_model_account(tmp_path, mid, trades, *, cash=100_000.0, positions=None):
    d = tmp_path / "paper"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"model_{mid}.json"
    p.write_text(json.dumps({"cash": cash, "initial_cash": 100_000.0,
                             "positions": positions or {}, "trades": trades},
                            ensure_ascii=False), encoding="utf-8")
    return p


def test_live_metrics_excludes_reversal_sell_from_win_rate_and_realized(tmp_path):
    _write_model_account(tmp_path, "m_rev", _reversal_pair_scenario())
    r = compute(tmp_path, _M("m_rev"))
    assert r["n_trades"] == 0, "误卖那笔不应计入完整平仓笔数"
    assert r["realized_pnl"] == 0.0, "误卖的模拟盈亏 不应计入已实现盈亏合计"
    assert r["win_rate"] == 0.0


def test_live_metrics_normal_sell_still_counts(tmp_path):
    """反向测试: 正常 SELL 依然正常计入胜率与已实现盈亏。"""
    _write_model_account(tmp_path, "m_norm", _normal_cycle_scenario())
    r = compute(tmp_path, _M("m_norm"))
    assert r["n_trades"] == 1
    assert r["realized_pnl"] == pytest.approx(987.5)
    assert r["win_rate"] == 1.0


def test_live_metrics_mixed_scenario_does_not_cross_contaminate(tmp_path):
    _write_model_account(tmp_path, "m_mix",
                         _reversal_pair_scenario() + _normal_cycle_scenario())
    r = compute(tmp_path, _M("m_mix"))
    assert r["n_trades"] == 1, "只应计入正常那笔, 误卖那笔仍要被排除"
    assert r["realized_pnl"] == pytest.approx(987.5)


@pytest.fixture
def env(tmp_path):
    from app.api import models as models_api

    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(data_dir, mid):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="冲正排除测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=100_000.0, status="running", listed=True)
    return ModelStore(str(data_dir)).save(m)


def test_run_curve_excludes_reversal_pair_pnl(env):
    _make_model(env.dd, "m_curve1")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_curve1")
    acc.buy("600001", 10.0, 1000, as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    real_sell = acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    assert real_sell["status"] == "ok"
    normal_pnl = real_sell["trade"]["realized_pnl"]

    with acc._txn():
        acc.state["trades"].extend(_reversal_pair_scenario())
        acc._save()

    r = env.client.get("/api/models/m_curve1/detail")
    assert r.status_code == 200, r.text
    by_date = {row["date"]: row["equity"] for row in r.json()["run_curve"]}
    assert _REVERSED_DATE not in by_date, "冲正配对不该在收益曲线上产生任何一天的数据点"
    assert by_date["2026-07-05"] == pytest.approx(100_000.0 + normal_pnl, abs=0.01)


def test_model_actions_excludes_the_erroneous_sell_action(env):
    from app.services.model_runner import record_action

    _make_model(env.dd, "m_actions1")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_actions1")
    buy = acc.buy(_PLAN_CODE, 7.3, 1200, as_of=_OPEN_DATE, allow_history=True)
    assert buy["status"] == "ok"
    acc.mark_available(_PLAN_CODE)
    sell_id = _EXAMPLE_SELL_ID
    erroneous_sell = _sell(_REVERSED_DATE, _PLAN_CODE, 1200, 7.50,
                           realized_pnl=224.25, source_action_id=sell_id)
    reversal = _reversal_buy(_REVERSED_DATE, _PLAN_CODE, 1200,
                             acc.state["positions"][_PLAN_CODE]["cost_amount"],
                             sell_action_id=sell_id)
    with acc._txn():
        acc.state["trades"].extend([erroneous_sell, reversal])
        acc._save()


    record_action(str(env.dd), "m_actions1",
                  {"action_id": sell_id, "side": "sell", "code": _PLAN_CODE,
                   "reason": "模拟调仓卖出"})
    record_action(str(env.dd), "m_actions1",
                  {"action_id": "unrelated_buy_1", "side": "buy", "code": "600001",
                   "reason": "正常建仓"})

    r = env.client.get("/api/models/m_actions1/actions")
    assert r.status_code == 200, r.text
    ids_shown = {a.get("action_id") for a in r.json()["items"]}
    assert sell_id not in ids_shown, "误卖那笔委托记录不该出现在成交流水里"
    assert "unrelated_buy_1" in ids_shown, "无关的正常委托不该被误伤"


def test_run_curve_normal_cycle_unaffected(env):
    """反向测试: 没有冲正记录时, 正常交易的运行收益曲线不受影响。"""
    _make_model(env.dd, "m_curve2")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_curve2")
    acc.buy("600001", 10.0, 1000, as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    real_sell = acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    normal_pnl = real_sell["trade"]["realized_pnl"]

    r = env.client.get("/api/models/m_curve2/detail")
    by_date = {row["date"]: row["equity"] for row in r.json()["run_curve"]}
    assert by_date["2026-07-05"] == pytest.approx(100_000.0 + normal_pnl, abs=0.01)


def _fake_request(tmp_path, username=""):
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=str(tmp_path)))
    state = types.SimpleNamespace(repo=repo, frontend_username=username)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state), state=state)


def test_account_payload_realized_total_excludes_reversal_pair(tmp_path):
    from app.api.user_bff import common as compat

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="account")
    acc.buy("600001", 10.0, 1000, name="测试股", as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    real_sell = acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    normal_pnl = real_sell["trade"]["realized_pnl"]
    with acc._txn():
        acc.state["trades"].extend(_reversal_pair_scenario())
        acc._save()

    payload = compat._account_payload(_fake_request(tmp_path, username=""))
    assert payload["realized_pnl"] == pytest.approx(normal_pnl, abs=0.01), \
        "误卖的模拟盈亏不应计入交割单/账户汇总口径的已实现盈亏合计"

    assert len(payload["closed_positions"]) == 1
    assert payload["closed_positions"][0]["code"] == "600001"

    codes_in_trades = [t["code"] for t in payload["trades"]]
    assert codes_in_trades.count(_REVERSAL_CODE) == 1, \
        "只应看到建仓BUY一条; 误卖SELL与冲正BUY不该出现在交割单响应里"
    assert len(acc.state["trades"]) == 5, "磁盘账本仍是完整5条(600001正常BUY+SELL 2条, 另一标的建仓BUY+误卖SELL+冲正BUY 3条), 未被删改"


def test_account_payload_realized_total_normal_cycle_unaffected(tmp_path):
    """反向测试: 没有冲正记录的账户, 已实现盈亏合计与已清仓不受影响。"""
    from app.api.user_bff import common as compat

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="account")
    acc.buy("600001", 10.0, 1000, name="测试股", as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    real_sell = acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    normal_pnl = real_sell["trade"]["realized_pnl"]

    payload = compat._account_payload(_fake_request(tmp_path, username=""))
    assert payload["realized_pnl"] == pytest.approx(normal_pnl, abs=0.01)
    assert len(payload["closed_positions"]) == 1


def test_plan_history_excludes_reversal_pair():
    from app.api.user_bff.common import _build_plan_history

    trades = _sample_reversal_trio()
    days = _build_plan_history(trades, {_PLAN_CODE: 7.80})
    by_date = {day["date"]: day for day in days}

    assert _REVERSED_DATE not in by_date
    original = by_date[_OPEN_DATE]
    assert original["sold_count"] == 0 and original["holding_count"] == 1
    outcome = original["signals"][0]["outcome"]
    assert outcome["status"] == "持有中"
    assert outcome["pnl"] == pytest.approx(600.0, abs=0.01)
    assert original["realized_pnl"] == 0.0
    assert original["float_pnl"] == pytest.approx(600.0, abs=0.01)
    assert original["total_pnl"] == pytest.approx(600.0, abs=0.01)


def test_plan_history_normal_cycle_unaffected_by_exclusion():
    """反向测试: 没有冲正标记的正常周期, plan_history 的排除过滤不能误伤。"""
    from app.api.user_bff.common import _build_plan_history

    days = _build_plan_history(_normal_cycle_scenario(), {})
    assert len(days) == 1
    d = days[0]
    assert d["sold_count"] == 1 and d["realized_pnl"] == pytest.approx(987.5)


def test_account_payload_trades_carry_excluded_from_stats_flag(tmp_path):

    from app.api.user_bff import common as compat

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="account")
    acc.buy("600001", 10.0, 1000, name="测试股", as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    with acc._txn():
        acc.state["trades"].extend(_reversal_pair_scenario())
        acc._save()


    on_disk_ids = {t.get("source_action_id") for t in acc.state["trades"]}
    assert {"sell_action_1", "restore_sell_action_1"} <= on_disk_ids

    payload = compat._account_payload(_fake_request(tmp_path, username=""))
    ids_shown = {t.get("source_action_id") for t in payload["trades"]}
    assert "sell_action_1" not in ids_shown, "误卖SELL不该再出现在成交/交割单列表里"
    assert "restore_sell_action_1" not in ids_shown, "冲正BUY同理不该出现"

    for key in ("deals", "today_deals", "history_deals", "delivery_records"):
        shown_ids = {t.get("source_action_id") for t in payload[key]}
        assert not ({"sell_action_1", "restore_sell_action_1"} & shown_ids), key


    normal_trades = [t for t in payload["trades"] if t.get("code") == "600001"]
    assert len(normal_trades) == 2


def _sample_reversal_trio(*, date=_REVERSED_DATE, buy_date=_OPEN_DATE):
    buy = _buy(buy_date, _PLAN_CODE, 1200, 7.3, source_action_id=_PLAN_BUY_ID, fee=7.25)
    erroneous_sell = _sell(date, _PLAN_CODE, 1200, 7.5, realized_pnl=224.25,
                           source_action_id=_EXAMPLE_SELL_ID, fee=8.5)
    reversal = _reversal_buy(date, _PLAN_CODE, 1200, 8767.25,
                             sell_action_id=_EXAMPLE_SELL_ID)
    return buy, erroneous_sell, reversal


def test_snapshot_recent_trades_excludes_reversal_pair(tmp_path):
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_snap1")
    buy, erroneous_sell, reversal = _sample_reversal_trio()
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()
    snap = acc.snapshot({})
    ids_shown = {t.get("source_action_id") for t in snap["recent_trades"]}
    assert _EXAMPLE_SELL_ID not in ids_shown, "账户快照的近期买卖不该出现误卖那笔SELL"
    assert f"restore_{_EXAMPLE_SELL_ID}" not in ids_shown, "也不该出现对应的冲正BUY"
    assert _PLAN_BUY_ID in ids_shown, "原始建仓不受影响"


def test_snapshot_recent_trades_normal_cycle_unaffected(tmp_path):
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_snap2")
    acc.buy("600001", 10.0, 1000, as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    snap = acc.snapshot({})
    assert len(snap["recent_trades"]) == 2, "没有冲正记录时, 近期买卖不受影响"


def test_model_accounts_today_and_total_exclude_reversal_pair(env):
    from datetime import date as _date_cls

    _make_model(env.dd, "m_acctsum1")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_acctsum1")
    today_str = _date_cls.today().isoformat()
    buy, erroneous_sell, reversal = _sample_reversal_trio(date=today_str)
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()

    r = env.client.get("/api/models/accounts")
    assert r.status_code == 200, r.text
    row = {it["id"]: it for it in r.json()["items"]}["m_acctsum1"]
    assert row["n_trades_total"] == 1, "误卖SELL+冲正BUY两笔应被排除, 只剩建仓BUY"
    assert row["today_trades"] == 0, "误卖SELL+冲正BUY都发生在'今天', 排除后今日交割应为0"


def test_model_accounts_normal_cycle_unaffected(env):
    _make_model(env.dd, "m_acctsum2")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_acctsum2")
    acc.buy("600001", 10.0, 1000, as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)
    r = env.client.get("/api/models/accounts")
    row = {it["id"]: it for it in r.json()["items"]}["m_acctsum2"]
    assert row["n_trades_total"] == 2, "没有冲正记录时, 累计交易数不受影响"


def test_model_detail_actions_field_excludes_reversal_pair(env):
    from app.services.model_runner import record_action

    _make_model(env.dd, "m_detailact1")
    acc = PaperAccount(str(env.dd), initial_cash=100_000.0, account_id="model_m_detailact1")
    buy, erroneous_sell, reversal = _sample_reversal_trio()
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()
    record_action(str(env.dd), "m_detailact1",
                  {"action_id": _EXAMPLE_SELL_ID, "side": "sell", "code": _PLAN_CODE,
                   "reason": "模拟调仓卖出"})
    record_action(str(env.dd), "m_detailact1",
                  {"action_id": "unrelated_buy_1", "side": "buy", "code": "600001",
                   "reason": "正常建仓"})

    r = env.client.get("/api/models/m_detailact1/detail")
    assert r.status_code == 200, r.text
    ids_shown = {a.get("action_id") for a in r.json()["actions"]}
    assert _EXAMPLE_SELL_ID not in ids_shown, "model_detail 的 actions 字段也不该漏过滤"
    assert "unrelated_buy_1" in ids_shown, "无关的正常委托不该被误伤"


def test_front_model_actions_excludes_the_erroneous_sell_action(tmp_path):
    from app.api.user_bff.account import front_model_actions
    from app.services.model_runner import record_action

    _make_model(tmp_path, "m_frontact1")
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_frontact1")
    buy, erroneous_sell, reversal = _sample_reversal_trio()
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()
    record_action(str(tmp_path), "m_frontact1",
                  {"action_id": _EXAMPLE_SELL_ID, "side": "sell", "code": _PLAN_CODE,
                   "reason": "模拟调仓卖出"})
    record_action(str(tmp_path), "m_frontact1",
                  {"action_id": "unrelated_buy_1", "side": "buy", "code": "600001",
                   "reason": "正常建仓"})

    result = front_model_actions(_fake_request(tmp_path), model_id="m_frontact1", limit=30)
    ids_shown = {a.get("action_id") for a in result["items"]}
    assert _EXAMPLE_SELL_ID not in ids_shown, "用户端首页模型操作记录不该出现误卖那笔委托"
    assert "unrelated_buy_1" in ids_shown, "无关的正常委托不该被误伤"


def test_front_model_actions_unlisted_model_still_hidden(tmp_path):
    """反向测试(不是本次修复范围, 但确认没有连带破坏原有的"未上架不暴露"闸门)。"""
    from app.api.user_bff.account import front_model_actions
    from app.services.quant_models import Genome, ModelStore, QuantModel

    m = QuantModel(id="m_unlisted1", name="未上架模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio", params={}, holding_days=1,
                                 max_positions=30),
                   initial_capital=100_000.0, status="candidate", listed=False)
    ModelStore(str(tmp_path)).save(m)
    result = front_model_actions(_fake_request(tmp_path), model_id="m_unlisted1", limit=30)
    assert result == {"model_id": "", "model_name": "", "items": []}


def test_portfolio_payload_today_trades_exclude_reversal_pair(tmp_path):
    from datetime import date as _date_cls

    from app.api.user_bff.snapshot import _portfolio_payload
    from app.services.quant_models import ModelStore

    _make_model(tmp_path, "m_portfolio1")
    m = ModelStore(str(tmp_path)).get("m_portfolio1")
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_portfolio1")
    today_str = _date_cls.today().isoformat()


    buy, erroneous_sell, reversal = _sample_reversal_trio(date=today_str, buy_date=_OPEN_DATE)
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()

    payload = _portfolio_payload(m, str(tmp_path), request=None, prices={})
    assert payload is not None
    assert not any(t.get("code") == _PLAN_CODE for t in payload["today_sells"]), (
        "误卖SELL不该出现在'模型排行榜'的今日卖出里(面向任意登录用户查看任意上架模型)")
    assert not any(t.get("code") == _PLAN_CODE for t in payload["today_buys"]), (
        "冲正BUY也不该出现在今日买入里")


def test_portfolio_payload_normal_trades_unaffected(tmp_path):
    from datetime import date as _date_cls

    from app.api.user_bff.snapshot import _portfolio_payload
    from app.services.quant_models import ModelStore

    _make_model(tmp_path, "m_portfolio2")
    m = ModelStore(str(tmp_path)).get("m_portfolio2")
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_portfolio2")
    today_str = _date_cls.today().isoformat()
    acc.buy("600001", 10.0, 1000, as_of=today_str, allow_history=True)

    payload = _portfolio_payload(m, str(tmp_path), request=None, prices={})
    assert any(t.get("code") == "600001" for t in payload["today_buys"]), (
        "没有冲正记录时, 正常今日买入不该被误伤")


def test_cash_flow_excludes_reversal_pair(tmp_path):
    from app.api import qtadmin

    app = FastAPI()
    app.include_router(qtadmin.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app)

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_cashflow1")
    buy, erroneous_sell, reversal = _sample_reversal_trio()
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()

    r = client.get("/api/qtadmin/cash_flow", params={"account_id": "model_m_cashflow1"})
    assert r.status_code == 200, r.text
    shown_ids = {it.get("source_action_id") for it in r.json()["items"]}
    assert _EXAMPLE_SELL_ID not in shown_ids, "资金流水不该出现误卖那笔SELL"
    assert f"restore_{_EXAMPLE_SELL_ID}" not in shown_ids, "资金流水不该出现冲正那笔BUY"
    assert _PLAN_BUY_ID in shown_ids, "原始建仓不受影响"


def test_cash_flow_normal_cycle_unaffected(tmp_path):
    from app.api import qtadmin

    app = FastAPI()
    app.include_router(qtadmin.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    client = TestClient(app)

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_cashflow2")
    acc.buy("600001", 10.0, 1000, as_of="2026-07-01", allow_history=True)
    acc.mark_available("600001")
    acc.sell("600001", 11.0, 1000, as_of="2026-07-05", allow_history=True)

    r = client.get("/api/qtadmin/cash_flow", params={"account_id": "model_m_cashflow2"})
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 2, "没有冲正记录时, 资金流水条数不受影响"


def test_reflect_excludes_erroneous_sell_from_closed_trades(tmp_path):
    from app.services import model_reflection
    from app.services.model_runner import record_action

    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_reflect1")
    buy, erroneous_sell, reversal = _sample_reversal_trio()
    with acc._txn():
        acc.state["trades"].extend([buy, erroneous_sell, reversal])
        acc._save()


    record_action(str(tmp_path), "m_reflect1",
                  {"action_id": _PLAN_BUY_ID, "side": "BUY", "code": _PLAN_CODE,
                   "date": _OPEN_DATE, "price": 7.3, "reason": "建仓"})
    record_action(str(tmp_path), "m_reflect1",
                  {"action_id": _EXAMPLE_SELL_ID, "side": "SELL", "code": _PLAN_CODE,
                   "date": _REVERSED_DATE, "price": 7.5,
                   "reason": "模拟调仓卖出"})

    rec = model_reflection.reflect(str(tmp_path), "m_reflect1", "测试模型")
    assert rec.get("trades", 0) == 0, "误卖那对BUY/SELL排除后不该配出任何已平仓交易"
    assert rec.get("note") == "暂无已平仓交易可复盘"


def test_reflect_normal_cycle_unaffected(tmp_path):
    from app.services import model_reflection
    from app.services.model_runner import record_action

    record_action(str(tmp_path), "m_reflect2",
                  {"action_id": "n_buy_1", "side": "BUY", "code": "600001",
                   "date": "2026-07-01", "price": 10.0, "reason": "建仓"})
    record_action(str(tmp_path), "m_reflect2",
                  {"action_id": "n_sell_1", "side": "SELL", "code": "600001",
                   "date": "2026-07-05", "price": 11.0, "reason": "止盈"})

    rec = model_reflection.reflect(str(tmp_path), "m_reflect2", "测试模型")
    assert rec.get("trades") == 1, "没有冲正记录时, 正常已平仓交易照常计入复盘"
