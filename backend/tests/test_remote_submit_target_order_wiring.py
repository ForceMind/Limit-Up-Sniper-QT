from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-key-submit-order"
MID = "m_submit_order"
CAPITAL = 300_000.0
IN_RANK = 3


SUBMITTED = ["600002", "600001", "600003"]
PRICES = {"600002": 10.0, "600001": 12.0, "600003": 11.0}


def _make_model(data_dir):
    from app.services.quant_models import Genome, ModelStore, QuantModel

    m = QuantModel(
        id=MID, name="提交序演练", source="nn", status="running", listed=True,
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance",
                              "in_rank": IN_RANK, "out_rank": 6},
                      holding_days=5, max_positions=IN_RANK, max_exposure_pct=1.0),
        initial_capital=CAPITAL)
    return ModelStore(str(data_dir)).save(m)


def _env(tmp_path, monkeypatch, drift: float):

    from app.services import index_sources as idx
    from app.services import rebalance_coordinator as rc

    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    monkeypatch.setattr(rc, "decide_exposure", lambda *args: (drift, {"source": "fixture"}))
    app.state.strategy_engine = None
    _make_model(tmp_path)


    monkeypatch.setattr(idx, "stock_realtime", lambda codes: (
        {c: {"last_price": PRICES[c], "bid1": PRICES[c], "ask1": PRICES[c],
            "prev_close": PRICES[c]}
         for c in codes if c in PRICES}, "wiring-test"))

    seen: dict = {}
    _orig_execute = rc.execute


    def _spy(data_dir, model, targets, prices, as_of, exposure, untradable=None, **kw):
        seen["targets"] = [dict(t) for t in targets]
        seen["untradable"] = untradable
        return _orig_execute(data_dir, model, targets, prices, as_of, exposure,
                             untradable=untradable, **kw)

    monkeypatch.setattr(rc, "execute", _spy)
    return TestClient(app), seen


def _submit(client):
    return client.post("/api/remote/task",
                       json={"task": "submit_target_portfolio", "model_id": MID,
                             "targets": [{"code": c} for c in SUBMITTED]},
                       headers={"X-API-Key": _KEY})


def _account(tmp_path):
    from app.services.paper_account import PaperAccount

    return PaperAccount(tmp_path, initial_cash=CAPITAL, account_id=f"model_{MID}")


def test_weak_market_slot_goes_to_first_submitted_not_lowest_code(tmp_path, monkeypatch):

    client, seen = _env(tmp_path, monkeypatch, drift=0.33)

    r = _submit(client)
    assert r.status_code == 200, r.text
    body = r.json()


    assert body["exposure"] == pytest.approx(0.33), (
        f"趋势择时没翻到降仓侧, n_eff 不会紧张: {body.get('exposure')} / {body.get('trend')}")
    assert len(seen.get("targets") or []) == 3, (
        f"目标不是 3 只, 名额闸(n_eff=1)就不构成取舍: {seen.get('targets')}")
    assert body["bought"] == 1, "回归校验失败，请检查上方断言"
    assert body["skips"].get("降仓只数上限") == 2, (
        f"另外两只必须是被**名额闸**挡下的; 若是别的原因, 本测试测的就不是名额分配: "
        f"{body['skips']}")


    assert [t["code"] for t in seen["targets"]] == SUBMITTED, (
        f"转发给执行层的目标顺序不是提交序: {[t['code'] for t in seen['targets']]} "
        f"!= {SUBMITTED}。按代码升序会得到 {sorted(SUBMITTED)} —— 那正是 2026-08-22 "
        f"那个 P0 的形状(只不过换到了这条入口)")


    held = sorted(_account(tmp_path).state.get("positions", {}))
    assert held == [SUBMITTED[0]], (
        f"弱市唯一名额买错了票: 实际持 {held}, 应为提交序第一只 {SUBMITTED[0]}。"
        f"按代码升序会买成 {sorted(SUBMITTED)[0]}, 按代码降序会买成 {sorted(SUBMITTED)[-1]}")


def test_control_all_three_are_buyable(tmp_path, monkeypatch):

    client, seen = _env(tmp_path, monkeypatch, drift=1.0)

    r = _submit(client)
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["exposure"] == pytest.approx(1.0), (
        f"对照组必须是满仓侧(n_eff=in_rank=3, 名额不紧张): {body.get('exposure')}")
    assert [t["code"] for t in seen["targets"]] == SUBMITTED, (
        f"满仓侧的转发序同样应是提交序: {seen.get('targets')}")
    assert body["bought"] == 3, f"三只应全部买进(证明它们各自都可买): {body}"
    assert not body["skips"], f"满仓侧不该有任何跳过: {body['skips']}"
    assert sorted(_account(tmp_path).state.get("positions", {})) == sorted(SUBMITTED)
