from __future__ import annotations

import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import qtadmin as qtadmin_api


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.include_router(qtadmin_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    return TestClient(app), tmp_path


def _account_file(paper_dir, name: str, trades: list[dict]) -> None:
    paper_dir.mkdir(parents=True, exist_ok=True)
    (paper_dir / f"{name}.json").write_text(
        json.dumps({"trades": trades}, ensure_ascii=False), encoding="utf-8")


def test_cash_flow_cannot_traverse_via_account_id(client):

    c, tmp_path = client
    (tmp_path / "paper").mkdir(parents=True)
    outside = tmp_path / "secret_area"
    outside.mkdir(parents=True)
    (outside / "leak.json").write_text(
        json.dumps({"trades": [{"date": "2026-08-01", "side": "BUY", "code": "600000"}]}),
        encoding="utf-8",
    )

    r = c.get("/api/qtadmin/cash_flow", params={"account_id": "../secret_area/leak"})
    assert r.status_code == 200, r.text
    assert r.json()["items"] == [], "穿越读成功了, 泄露了 paper/ 目录之外的账户流水"


def test_cash_flow_rejects_traversal_id_no_crash(client):
    c, tmp_path = client
    (tmp_path / "paper").mkdir(parents=True)
    r = c.get("/api/qtadmin/cash_flow", params={"account_id": "../../etc/passwd"})
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [], "total": 0}


def test_cash_flow_normal_model_account(client):
    c, tmp_path = client
    _account_file(tmp_path / "paper", "model_abc123", [
        {"date": "2026-08-01", "side": "BUY", "code": "600000", "name": "浦发银行"},
    ])

    r = c.get("/api/qtadmin/cash_flow", params={"account_id": "model_abc123"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["code"] == "600000"


def test_cash_flow_chinese_username_account_not_falsely_rejected(client):
    """account_id 形如 `user_<中文用户名>_<model_id>` 是合法形状(用户名允许中文),
    不能被字符集白名单误伤成"查无此账户"。"""
    c, tmp_path = client
    acc_id = "user_张三_m_abc123"
    _account_file(tmp_path / "paper", acc_id, [
        {"date": "2026-08-02", "side": "SELL", "code": "000001", "name": "平安银行"},
    ])

    r = c.get("/api/qtadmin/cash_flow", params={"account_id": acc_id})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, f"中文用户名账户被误当非法拒绝: {body}"
    assert body["items"][0]["code"] == "000001"


def test_cash_flow_no_account_id_aggregates_model_accounts(client):
    """account_id 为空的既有语义(汇总所有 model_* 账户)不受影响。"""
    c, tmp_path = client
    _account_file(tmp_path / "paper", "model_a", [{"date": "2026-08-01", "side": "BUY", "code": "1"}])
    _account_file(tmp_path / "paper", "model_b", [{"date": "2026-08-02", "side": "BUY", "code": "2"}])

    r = c.get("/api/qtadmin/cash_flow")
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 2
