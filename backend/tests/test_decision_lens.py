"""决策透视(决策审计落盘/查询/GBDT解剖)测试。"""
import pytest

from app.services.decision_log import get_decision, log_decision, read_decisions
from app.services.gbdt_model import load_cached


def test_log_and_read_roundtrip(tmp_path):
    rid = log_decision(tmp_path, {"model_id": "m1", "model_kind": "gbdt", "code": "600000",
                                  "decision": "rejected", "reason": "gbdt_below_threshold",
                                  "score": 0.41, "threshold": 0.47,
                                  "features": {"vr20": 1.8}})
    log_decision(tmp_path, {"model_id": "m1", "model_kind": "gbdt", "code": "000001",
                            "decision": "bought", "reason": "", "score": 0.55,
                            "threshold": 0.47, "price": 10.5, "qty": 300})
    log_decision(tmp_path, {"model_id": "m2", "model_kind": "genetic", "code": "000002",
                            "decision": "rejected", "reason": "factor_filter",
                            "features": {"vr": 5.2, "pos_pct": 0.8},
                            "thresholds": {"vr_min": 1.5, "vr_max": 3.0, "pos_max": 0.35}})
    all_ = read_decisions(tmp_path)
    assert all_["total"] == 3
    assert all_["items"][0]["code"] == "000002"
    only_m1 = read_decisions(tmp_path, model_id="m1")
    assert only_m1["total"] == 2
    bought = read_decisions(tmp_path, decision="bought")
    assert bought["total"] == 1 and bought["items"][0]["price"] == 10.5
    rec = get_decision(tmp_path, rid)
    assert rec and rec["score"] == 0.41 and rec["features"]["vr20"] == 1.8


def test_read_pagination_and_date_filter(tmp_path):
    for i in range(5):
        log_decision(tmp_path, {"model_id": "m", "code": f"c{i}", "decision": "rejected",
                                "reason": "x"})
    page = read_decisions(tmp_path, limit=2, offset=2)
    assert page["total"] == 5 and len(page["items"]) == 2
    none = read_decisions(tmp_path, date="1999-01-01")
    assert none["total"] == 0


def test_explanation_needs_model_provider(monkeypatch):
    from app.services.nn_resolver import PrivateModelUnavailable
    monkeypatch.delenv("QT_PRIVATE_MODELS_PACKAGE", raising=False)
    with pytest.raises(PrivateModelUnavailable):
        load_cached("demo", {})
