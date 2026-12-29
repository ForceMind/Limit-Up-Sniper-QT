from __future__ import annotations

import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import qtadmin as qtadmin_api


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(qtadmin_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)


    monkeypatch.setattr(
        "app.services.stock_names.heal_names",
        lambda repo, rows, code_key="code": [
            r.update(name={"600000": "浦发银行", "600519": "贵州茅台"}.get(str(r.get(code_key)), ""))
            for r in rows if isinstance(r, dict)
        ] and None,
    )
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _write_rejections(dd, rows):
    p = dd / "risk_rejections.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def test_risk_rejections_q_matches_name_not_only_code(env):
    """q="茅台" 这类中文名称查询要能命中——旧实现只匹配 code, 会得到空列表。"""
    _write_rejections(env.dd, [
        {"ts": "2026-08-05T10:00:00+08:00", "account": "model_a", "side": "BUY",
         "code": "600519", "qty": 100, "price": 10.0, "reasons": ["测试"]},
        {"ts": "2026-08-05T10:01:00+08:00", "account": "model_a", "side": "BUY",
         "code": "600000", "qty": 100, "price": 10.0, "reasons": ["测试"]},
    ])
    r = env.client.get("/api/qtadmin/risk_rejections", params={"q": "茅台"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["code"] == "600519"
    assert body["items"][0]["name"] == "贵州茅台"


def test_risk_rejections_q_still_matches_code(env):
    """回归: 按代码筛选(旧行为)不受影响。"""
    _write_rejections(env.dd, [
        {"ts": "2026-08-05T10:00:00+08:00", "account": "model_a", "side": "BUY",
         "code": "600519", "qty": 100, "price": 10.0, "reasons": ["测试"]},
        {"ts": "2026-08-05T10:01:00+08:00", "account": "model_a", "side": "BUY",
         "code": "600000", "qty": 100, "price": 10.0, "reasons": ["测试"]},
    ])
    r = env.client.get("/api/qtadmin/risk_rejections", params={"q": "600000"})
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["code"] == "600000"


def test_risk_rejections_q_paginates_correctly_after_name_match(env):
    """先筛后切片同样适用于按名称筛的这条新路径(与 code 筛选那条同一原则)。"""
    rows = [{"ts": f"2026-08-05T10:{i:02d}:00+08:00", "account": "model_a", "side": "BUY",
            "code": "600519", "qty": 100, "price": 10.0, "reasons": ["测试"]} for i in range(5)]
    _write_rejections(env.dd, rows)
    r = env.client.get("/api/qtadmin/risk_rejections", params={"q": "茅台", "limit": 2, "offset": 2})
    body = r.json()
    assert body["total"] == 5
    assert len(body["items"]) == 2


def _write_paper_account(dd, account_id, trades):
    paper = dd / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    (paper / f"{account_id}.json").write_text(
        json.dumps({"trades": trades}, ensure_ascii=False), encoding="utf-8")


def test_cash_flow_sorted_by_date_then_time(env):
    '同一天内按 time 降序(最新的在前), 不能只按 date 排导致同天乱序'
    _write_paper_account(env.dd, "model_m1", [
        {"date": "2026-08-05", "time": "09:35:00", "side": "BUY", "code": "600000", "amount": 1000},
        {"date": "2026-08-05", "time": "14:55:00", "side": "SELL", "code": "600000", "amount": 1100},
        {"date": "2026-08-05", "time": "10:10:00", "side": "BUY", "code": "600519", "amount": 2000},
    ])
    r = env.client.get("/api/qtadmin/cash_flow")
    assert r.status_code == 200, r.text
    times = [it["time"] for it in r.json()["items"]]
    assert times == ["14:55:00", "10:10:00", "09:35:00"], times


def test_cash_flow_sort_across_accounts_uses_time_too(env):
    """跨账户混排也要按 time 排, 不能因为按 account 文件枚举顺序而错乱。"""
    _write_paper_account(env.dd, "model_m1", [
        {"date": "2026-08-05", "time": "09:31:00", "side": "BUY", "code": "600000", "amount": 1000},
    ])
    _write_paper_account(env.dd, "model_m2", [
        {"date": "2026-08-05", "time": "14:57:00", "side": "SELL", "code": "600519", "amount": 2000},
    ])
    r = env.client.get("/api/qtadmin/cash_flow")
    items = r.json()["items"]
    assert items[0]["time"] == "14:57:00", "最新成交(跨账户)应该排第一"
