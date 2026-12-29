"""Paper model actions reach followers through the runtime."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from app.services.model_runtime import ModelRuntime, RouteOutcome, RunContext
from app.services.quant_models import Genome, ModelMetrics, QuantModel

AS_OF = date(2026, 7, 15)
FOLLOWER = "u_c5"
CODE = "600030"
PRICE = 25.0
PRICES = {CODE: PRICE}
ACTION_ID = "act_c5_deliver"


def _model(model_id: str, *, params: dict | None = None,
           strategy_id: str = "example_boll_breakout") -> QuantModel:
    g = Genome(strategy_id=strategy_id, params=params or {}, holding_days=3,
               max_positions=5, max_exposure_pct=0.8, stop_loss=-0.10)
    return QuantModel(id=model_id, name=f"C5演练({model_id})", source="test", genome=g,
                      metrics=ModelMetrics(), listed=True, initial_capital=1_000_000.0)


def _seed(dd: Path, model_id: str) -> None:
    '铺一笔**已经发生但还没投递**的模型买入'
    paper = dd / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    (paper / f"model_{model_id}.json").write_text(json.dumps({
        "cash": 900000.0,
        "initial_cash": 1_000_000.0,
        "positions": {CODE: {"code": CODE, "name": "测试股", "qty": 1000,
                             "available_qty": 1000, "cost_amount": 25000.0,
                             "entry_date": AS_OF.isoformat()}},
        "trades": [{"date": AS_OF.isoformat(), "side": "BUY", "code": CODE,
                    "name": "测试股", "price": PRICE, "qty": 1000, "amount": 25000.0,
                    "fee": 0.0, "source_action_id": ACTION_ID, "buy_weight": 0.025}],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    outbox = dd / "model_actions"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / f"{model_id}.jsonl").write_text(json.dumps({
        "date": AS_OF.isoformat(), "side": "BUY", "code": CODE, "name": "测试股",
        "price": PRICE, "qty": 1000, "reason": "测试", "action_id": ACTION_ID,
        "buy_weight": 0.025,
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    (paper / f"user_{FOLLOWER}_{model_id}.json").write_text(json.dumps({
        "cash": 1_000_000.0, "initial_cash": 1_000_000.0,
        "positions": {}, "trades": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (dd / "follows.json").write_text(json.dumps({
        FOLLOWER: {"model_id": model_id, "account_id": f"user_{FOLLOWER}_{model_id}",
                   "followed_at": "2026-07-14T00:00:00+00:00",
                   "start_ledger_idx": 0},
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def _follower_trades(dd: Path, model_id: str) -> list[dict]:
    p = dd / "paper" / f"user_{FOLLOWER}_{model_id}.json"
    return json.loads(p.read_text(encoding="utf-8")).get("trades", [])


class _DoNothingRoute:
    """一条什么都不做的新路径 —— 它甚至不知道 follow_engine 存在。"""

    name = "c5_do_nothing"
    uses_daily_marker = False

    def execute(self, model, ctx, ledger):
        return RouteOutcome(ok=True)


class _StrategyFailedRoute(_DoNothingRoute):
    """策略没算出来的路径(ok=False)。"""

    name = "c5_strategy_failed"

    def execute(self, model, ctx, ledger):
        return RouteOutcome(ok=False)


class _OptedOutRoute(_DoNothingRoute):
    """显式声明不投递的路径 —— 唯一被允许的豁免形式。"""

    name = "c5_opted_out"
    skip_follow_delivery = "测试用: 演示豁免必须写明理由, 不能默默不调"


def _ctx(dd: Path) -> RunContext:
    return RunContext(data_dir=str(dd), as_of=AS_OF, last_prices=dict(PRICES))


def test_do_nothing_route_still_delivers(tmp_path):
    '★C5 的核心判据: 新 Route 什么都不做, 跟随投递照样发生'
    m = _model("m_c5_nop")
    _seed(tmp_path, m.id)
    ModelRuntime().run(m, _ctx(tmp_path), _DoNothingRoute())

    trades = _follower_trades(tmp_path, m.id)
    assert len(trades) == 1, f"跟随者应收到 1 笔投递, 实际 {trades}"
    assert trades[0]["code"] == CODE and trades[0]["side"] == "BUY"

    assert trades[0]["date"] == AS_OF.isoformat()


def test_delivery_happens_even_when_strategy_failed(tmp_path):
    """策略当天没算出来, 积压动作照样投 —— 不该被连坐(与迁移前一致)。"""
    m = _model("m_c5_failed")
    _seed(tmp_path, m.id)
    ModelRuntime().run(m, _ctx(tmp_path), _StrategyFailedRoute())
    assert len(_follower_trades(tmp_path, m.id)) == 1


def test_opt_out_must_be_explicit(tmp_path):
    """豁免走 `skip_follow_delivery` 显式声明(能在 review 里被看见), 而不是默默不调。"""
    m = _model("m_c5_optout")
    _seed(tmp_path, m.id)
    ModelRuntime().run(m, _ctx(tmp_path), _OptedOutRoute())
    assert _follower_trades(tmp_path, m.id) == []


def test_already_ran_skip_does_not_deliver(tmp_path):
    """当日已运作 → 整轮 no-op, 不投递(行为与迁移前逐字相同)。

    投递不会因此丢: 它本就是拉模式, 下一轮运行/盘中 tick 会把积压补上。
    """
    from app.services.model_runner import _mark_ran

    m = _model("m_c5_ran")
    _seed(tmp_path, m.id)
    _mark_ran(str(tmp_path), m.id, AS_OF.isoformat())

    class _MarkedRoute(_DoNothingRoute):
        uses_daily_marker = True

    r = ModelRuntime().run(m, _ctx(tmp_path), _MarkedRoute())
    assert r.skipped == "already_ran"
    assert _follower_trades(tmp_path, m.id) == []


def test_external_rebalance_delivers(tmp_path):
    """External rebalancing delivers actions using the run date."""
    from app.services import model_runner as mr

    m = _model("m_c5_ext", params={"engine": "external_rebalance"},
               strategy_id="bar_nn_portfolio")
    _seed(tmp_path, m.id)
    res = mr.run_model_daily(m, data_dir=str(tmp_path), strategy_engine=None,
                             last_prices=dict(PRICES), as_of=AS_OF)

    trades = _follower_trades(tmp_path, m.id)
    assert len(trades) == 1, f"外部调仓分支没投递(断链回归!), 实际 {trades}"
    assert trades[0]["date"] == AS_OF.isoformat(), "投递 as_of 应为运行交易日"
    assert "model_id" not in res, "这一支的返回体历来没有 model_id, C5 不改形状"
