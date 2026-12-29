"""验证外部目标组合的模拟成交日期与历史补投授权。"""
from __future__ import annotations

import types
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services import index_sources
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, ModelStore, QuantModel

_KEY = "test-key-as-of-gate"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    monkeypatch.delenv("QT_PRIVATE_MODELS_PACKAGE", raising=False)
    quote = {"last_price": 10.0, "prev_close": 10.0, "bid1": 10.0, "ask1": 10.0}
    monkeypatch.setattr(index_sources, "stock_realtime",
                        lambda codes: ({code: quote for code in codes}, "test-fixture"))
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    m = QuantModel(id="m_asof_gate", name="闸测试", source="test", status="candidate",
                   listed=True, genome=Genome(strategy_id="test_portfolio",
                                             params={"engine": "external_rebalance"}))
    ModelStore(str(tmp_path)).save(m)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _post(env, as_of: str, allow_history: str | None = None):
    params = {"task": "submit_target_portfolio", "model_id": "m_asof_gate",
              "as_of": as_of}
    if allow_history is not None:
        params["allow_history"] = allow_history
    return env.client.post("/api/remote/task",
                           json={**params, "targets": [{"code": "600000"}]},
                           headers={"X-API-Key": _KEY})


@pytest.mark.parametrize("allow_history", [None, "false", "yes"])
def test_historical_requires_explicit_true(env, allow_history):
    day = (date.today() - timedelta(days=1)).isoformat()
    r = _post(env, day, allow_history=allow_history)
    assert r.status_code == 400, r.text
    assert "allow_history" in r.text


def test_future_is_400_even_with_flag(env):
    r = _post(env, "9999-12-31", allow_history="true")
    assert r.status_code == 400, r.text
    assert "未来" in r.text or "晚于今天" in r.text


def test_tomorrow_is_400(env):
    r = _post(env, (date.today() + timedelta(days=1)).isoformat())
    assert r.status_code == 400, r.text


@pytest.mark.parametrize("value", ["not-a-date", "20260201", "2026-02-30"])
def test_invalid_as_of_is_400_even_with_flag(env, value):
    r = _post(env, value, allow_history="true")
    assert r.status_code == 400, r.text
    assert "as_of" in r.text


def test_historical_with_flag_records_fill_on_requested_date(env):
    day = (date.today() - timedelta(days=1)).isoformat()
    r = _post(env, day, allow_history="true")
    assert r.status_code == 200, r.text
    assert r.json()["bought"] == 1, r.text
    account = PaperAccount(env.dd, account_id="model_m_asof_gate")
    assert [trade["date"] for trade in account.state["trades"]] == [day]


def test_today_unaffected(env):
    r = _post(env, date.today().isoformat())
    assert r.status_code == 200, r.text
    assert r.json()["bought"] == 1, r.text
