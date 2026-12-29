'管理端成交流水分页接口 `GET /api/models/{id}/trades`(阶段2 后端 3/4)'
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.api import models_runtime as mr_api


@pytest.fixture
def env(tmp_path):
    app = FastAPI()
    app.include_router(mr_api.router)
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(dd, mid="m_tr0000001"):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="成交流水测试模型", source="test",
                   genome=Genome(strategy_id="example_ma_golden_cross", params={},
                                 max_positions=5),
                   status="active", listed=True, initial_capital=100_000.0)
    return ModelStore(str(dd)).save(m)


def _trade(date, side, code, *, qty=1000, price=10.0, aid="", fee_detail=True,
           realized=None, name="测试股"):
    t = {"date": date, "time": "09:31:00", "side": side, "code": code, "name": name,
         "price": price, "qty": qty, "amount": round(price * qty, 2), "fee": 6.5}
    if fee_detail:
        t["fee_detail"] = {"commission": 5.0, "stamp": 0.0, "transfer": 0.1,
                           "impact": 1.4, "total": 6.5}
    if realized is not None:
        t["realized_pnl"] = realized
    if aid:
        t["source_action_id"] = aid
    return t


def _write_ledger(dd, mid, trades, *, cash=100_000.0):
    (dd / "paper").mkdir(exist_ok=True)
    (dd / "paper" / f"model_{mid}.json").write_text(json.dumps(
        {"initial_cash": 100_000.0, "cash": cash, "positions": {}, "trades": trades},
        ensure_ascii=False), encoding="utf-8")


def _get(env, mid, **q):
    r = env.client.get(f"/api/models/{mid}/trades", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_suspended_sell_reversal_pair_is_excluded(env):
    '误卖 SELL + 冲正 BUY 两笔都不得出现在成交流水里'
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [
        _trade("2026-08-20", "BUY", "600000", aid="act_buy1"),
        _trade("2026-08-25", "SELL", "600000", aid="act_bad1", realized=-300.0),
        _trade("2026-08-26", "BUY", "600000", aid="restore_act_bad1"),
        _trade("2026-08-27", "SELL", "600001", aid="act_ok1", realized=200.0),
    ])
    body = _get(env, mid)
    ids = [t["source_action_id"] for t in body["items"]]
    assert "act_bad1" not in ids, "原始误卖没被排除 —— 它会被当成一笔真实完成的交易"
    assert "restore_act_bad1" not in ids, "冲正买回没被排除"
    assert ids == ["act_ok1", "act_buy1"], ids
    assert body["total"] == 2 and body["excluded_reversed"] == 2, body


def test_reversal_judgement_matches_actions_endpoint(env):
    """同一对冲正配对, `/trades` 与 `/actions` 必须排掉**同一笔**(口径不许分叉)。"""
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [
        _trade("2026-08-25", "SELL", "600000", aid="act_bad1", realized=-300.0),
        _trade("2026-08-26", "BUY", "600000", aid="restore_act_bad1"),
        _trade("2026-08-27", "SELL", "600001", aid="act_ok1", realized=200.0),
    ])


    ap = env.dd / "model_actions"
    ap.mkdir(exist_ok=True)
    (ap / f"{mid}.jsonl").write_text("\n".join(json.dumps(a, ensure_ascii=False) for a in [
        {"date": "2026-08-25", "side": "SELL", "code": "600000", "action_id": "act_bad1"},
        {"date": "2026-08-27", "side": "SELL", "code": "600001", "action_id": "act_ok1"},
    ]) + "\n", encoding="utf-8")

    trades_ids = {t["source_action_id"] for t in _get(env, mid)["items"]}
    r = env.client.get(f"/api/models/{mid}/actions")
    assert r.status_code == 200, r.text
    action_ids = {a.get("action_id") for a in r.json()["items"]}
    assert "act_bad1" not in trades_ids and "act_bad1" not in action_ids
    assert "act_ok1" in trades_ids and "act_ok1" in action_ids
    assert trades_ids & {"act_bad1", "act_ok1"} == action_ids & {"act_bad1", "act_ok1"}


def test_reads_through_the_canonical_display_entry(env, monkeypatch):
    '成交表必须走 `control_store.account_trades()`'
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [_trade("2026-08-20", "BUY", "600000", aid="a1")])
    from app.services import control_store
    real, seen = control_store.account_trades, []

    def _spy(dd, acc):
        seen.append(getattr(acc, "account_id", ""))
        return real(dd, acc)

    monkeypatch.setattr(control_store, "account_trades", _spy)
    body = _get(env, mid)
    assert seen == [f"model_{mid}"], "没走唯一入口(或 account_id 拼错 → 切读后读到别人的账)"
    assert body["total"] == 1


def test_normal_account_is_untouched_by_exclusion(env):
    """没有冲正记录的账户, 排除逻辑必须是无操作(不误伤真实交易)。"""
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [_trade("2026-08-20", "BUY", "600000", aid="a1"),
                                _trade("2026-08-21", "SELL", "600000", aid="a2",
                                       realized=100.0)])
    body = _get(env, mid)
    assert body["total"] == 2 and body["excluded_reversed"] == 0


def test_fee_detail_and_realized_pnl_null_when_absent(env):
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [
        _trade("2026-08-20", "BUY", "600000", aid="a1"),
        _trade("2026-08-21", "SELL", "600000", aid="a2", fee_detail=False),
    ])
    items = {t["source_action_id"]: t for t in _get(env, mid)["items"]}
    assert items["a1"]["fee_detail"]["stamp"] == 0.0, "买入无印花税但字段要在"
    assert items["a1"]["realized_pnl"] is None, "买入不该有已实现盈亏"
    assert items["a2"]["fee_detail"] is None, "账本没有 fee_detail 时给 null, 不补 0"
    assert items["a2"]["realized_pnl"] is None, "账本没有 realized_pnl 时给 null"


def test_no_account_file_reports_why_it_is_zero(env):
    """从没交易过的模型: total=0 必须带上"为什么是 0"(不是一个哑巴 0)。"""
    mid = _make_model(env.dd).id
    body = _get(env, mid)
    assert body["total"] == 0 and body["items"] == []
    assert body["ledger_status"] == "no_account" and body["ledger_note"]


def test_corrupt_ledger_is_reported_not_silently_empty(env):
    mid = _make_model(env.dd).id
    (env.dd / "paper").mkdir(exist_ok=True)
    (env.dd / "paper" / f"model_{mid}.json").write_text("{坏了", encoding="utf-8")
    body = _get(env, mid)
    assert body["ledger_status"] == "corrupt" and "损坏" in body["ledger_note"]

    assert (env.dd / "paper" / f"model_{mid}.json").read_text(encoding="utf-8") == "{坏了"


def test_pagination_and_newest_first(env):
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [
        _trade(f"2026-08-{d:02d}", "BUY", "600000", aid=f"a{d}") for d in range(1, 11)])
    p1 = _get(env, mid, limit=3)
    assert [t["date"] for t in p1["items"]] == ["2026-08-10", "2026-08-09", "2026-08-08"]
    assert p1["total"] == 10 and p1["limit"] == 3 and p1["offset"] == 0
    p2 = _get(env, mid, limit=3, offset=3)
    assert [t["date"] for t in p2["items"]] == ["2026-08-07", "2026-08-06", "2026-08-05"]
    assert p2["total"] == 10, "total 是筛选后的总数, 不随分页变"


def test_side_and_month_filters(env):
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [
        _trade("2026-07-20", "BUY", "600000", aid="a1"),
        _trade("2026-08-20", "BUY", "600001", aid="a2"),
        _trade("2026-08-21", "SELL", "600001", aid="a3", realized=50.0),
    ])
    only_sell = _get(env, mid, side="SELL")
    assert only_sell["total"] == 1 and only_sell["items"][0]["side"] == "SELL"
    july = _get(env, mid, month="2026-07")
    assert july["total"] == 1 and july["items"][0]["date"] == "2026-07-20"
    both = _get(env, mid, side="buy", month="2026-08")
    assert both["total"] == 1 and both["items"][0]["source_action_id"] == "a2", \
        "side 应大小写不敏感, 且两个筛选要能叠加"


def test_bad_params_and_unknown_model(env):
    mid = _make_model(env.dd).id
    assert env.client.get(f"/api/models/{mid}/trades?side=HOLD").status_code == 400
    assert env.client.get(f"/api/models/{mid}/trades?month=2026").status_code == 400
    assert env.client.get(f"/api/models/{mid}/trades?limit=501").status_code == 422
    r = env.client.get("/api/models/m_nope/trades")
    assert r.status_code == 404 and "模型不存在" in r.text


def test_reading_does_not_create_or_touch_ledger(env):
    """`/trades` 绝不实例化 PaperAccount(构造会建文件、settle_t1 会落盘)。"""
    mid = _make_model(env.dd).id
    _write_ledger(env.dd, mid, [_trade("2026-08-20", "BUY", "600000", aid="a1")])
    before = {str(p.relative_to(env.dd)): (p.stat().st_mtime_ns, p.read_bytes())
              for p in sorted(Path(env.dd).rglob("*")) if p.is_file()}
    _get(env, mid)
    after = {str(p.relative_to(env.dd)): (p.stat().st_mtime_ns, p.read_bytes())
             for p in sorted(Path(env.dd).rglob("*")) if p.is_file()}
    assert after == before
