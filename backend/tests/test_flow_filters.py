from __future__ import annotations

import json

from app.services.decision_log import (
    list_decision_dates,
    list_decision_models,
    log_decision,
)
from app.services.risk_gateway import read_rejections


def _mk_rejections(dd, n=30):
    p = dd / "risk_rejections.jsonl"
    with p.open("w", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({
                "ts": f"2026-08-{'04' if i % 2 else '05'}T10:0{i % 10}:00+08:00",
                "account": f"model_m_{i % 3}", "side": "BUY",
                "code": f"{600000 + (i % 5):06d}", "qty": 100, "price": 10.0,
                "reasons": ["回撤闸"],
            }, ensure_ascii=False) + "\n")
    return p


def test_rejections_filter_then_paginate_not_reverse(tmp_path):
    """筛选必须在切片之前 —— 否则第二页会空(经典的"在第一页里筛")。"""
    _mk_rejections(tmp_path, n=30)

    all_hits = read_rejections(tmp_path, limit=100, offset=0, q="600001")
    assert all_hits["total"] == 6, all_hits["total"]
    p2 = read_rejections(tmp_path, limit=2, offset=2, q="600001")
    assert len(p2["items"]) == 2, "第二页空了 = 先切片后筛选(顺序反了)"
    assert p2["total"] == 6, "total 必须是筛选后的总数, 不是全量"
    assert all(it["code"] == "600001.SZ" or it["code"] == "600001" for it in p2["items"])


def test_rejections_filter_by_account_and_date(tmp_path):
    _mk_rejections(tmp_path, n=30)
    by_acc = read_rejections(tmp_path, limit=100, account="model_m_1")
    assert by_acc["total"] == 10
    assert {it["account"] for it in by_acc["items"]} == {"model_m_1"}

    by_day = read_rejections(tmp_path, limit=100, date="2026-08-05")
    assert by_day["total"] == 15
    assert all(it["ts"].startswith("2026-08-05") for it in by_day["items"])


def test_rejections_no_filter_unchanged(tmp_path):
    """回归: 不传筛选时行为与改动前一致(全量倒序分页)。"""
    _mk_rejections(tmp_path, n=30)
    r = read_rejections(tmp_path, limit=10, offset=0)
    assert r["total"] == 30 and len(r["items"]) == 10


def test_decision_models_lists_only_models_with_data(tmp_path):

    for _ in range(3):
        log_decision(tmp_path, {"model_id": "m_active", "model_name": "活跃模型",
                                "code": "600000", "decision": "bought", "reason": ""})
    log_decision(tmp_path, {"model_id": "m_rare", "model_name": "偶尔模型",
                            "code": "600001", "decision": "rejected", "reason": ""})

    items = list_decision_models(tmp_path)
    ids = [i["model_id"] for i in items]
    assert set(ids) == {"m_active", "m_rare"}, "只该列出真有决策记录的模型"
    n_by_id = {i["model_id"]: i["n"] for i in items}
    assert n_by_id == {"m_active": 3, "m_rare": 1}
    assert all(i["last_date"] for i in items), "要带最近一次决策日期, 供前端提示"


def test_decision_models_empty_when_no_log(tmp_path):
    assert list_decision_models(tmp_path) == []


def test_decision_dates_per_model(tmp_path):
    log_decision(tmp_path, {"model_id": "m_a", "code": "600000",
                            "decision": "bought", "reason": ""})
    log_decision(tmp_path, {"model_id": "m_b", "code": "600001",
                            "decision": "bought", "reason": ""})
    a = list_decision_dates(tmp_path, "m_a")
    both = list_decision_dates(tmp_path)
    assert len(a) == 1
    assert a == both, "同一天写的, 按模型筛与不筛应该是同一天(本用例只验日期提取本身)"
    assert list_decision_dates(tmp_path, "m_nope") == []
