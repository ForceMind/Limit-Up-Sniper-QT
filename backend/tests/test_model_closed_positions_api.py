from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.services.paper_account import PaperAccount


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)

    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(data_dir, mid="m_closed1"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="已清仓测试模型", source="nn",
                   genome=Genome(strategy_id="bar_nn_portfolio",
                                 params={"engine": "external_rebalance"},
                                 holding_days=1, max_positions=30),
                   initial_capital=300_000.0, status="running", listed=True)
    return ModelStore(str(data_dir)).save(m)


def test_closed_positions_from_raw_ledger_has_holding_days_and_trades(env):
    """账本原始 trades(字段是 fee 不是 total_fee)也要能算出持有天数+逐笔明细。"""
    _make_model(env.dd, "m_closed1")
    acc = PaperAccount(str(env.dd), initial_cash=300_000.0, account_id="model_m_closed1")

    acc.buy("600000", 10.0, 500, name="浦发银行", as_of="2026-08-03", at_time="09:31:00", allow_history=True)
    acc.settle_t1()
    r_sell = acc.sell("600000", 11.0, 500, as_of="2026-08-05", at_time="14:57:00", allow_history=True)
    assert r_sell["status"] == "ok", r_sell

    r = env.client.get("/api/models/m_closed1/closed_positions")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    c = body["items"][0]
    assert c["code"] == "600000"
    assert c["entry_date"] == "2026-08-03" and c["exit_date"] == "2026-08-05"
    assert c["holding_days"] == 3, "持有天数按交易日算(周一~周三=3), 不是自然日相减"
    assert len(c["trades"]) == 2, "每一天的成交明细要带上"
    assert [t["side"] for t in c["trades"]] == ["BUY", "SELL"]
    assert c["trades"][0]["date"] == "2026-08-03"


def test_still_holding_not_listed_as_closed(env):
    """只买没卖(还持有中)不该出现在已清仓里。"""
    _make_model(env.dd, "m_closed2")
    acc = PaperAccount(str(env.dd), initial_cash=300_000.0, account_id="model_m_closed2")
    acc.buy("600001", 10.0, 500, name="测试股", as_of="2026-08-03", allow_history=True)

    body = env.client.get("/api/models/m_closed2/closed_positions").json()
    assert body["total"] == 0 and body["items"] == []


def test_unknown_model_404(env):
    assert env.client.get("/api/models/m_nope/closed_positions").status_code == 404


def test_no_trades_returns_empty_not_error(env):
    """从没交易过的模型返回空列表, 不报错(前端显示"暂无已清仓记录")。"""
    _make_model(env.dd, "m_closed3")
    body = env.client.get("/api/models/m_closed3/closed_positions").json()
    assert body["total"] == 0
