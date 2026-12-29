from __future__ import annotations

import json

from app.services.decision_log import _to_cn, daily_stats, log_decision, read_decisions


def test_new_records_written_in_beijing_time(tmp_path):

    log_decision(tmp_path, {"model_id": "m1", "code": "600000", "decision": "bought"})
    rec = json.loads((tmp_path / "decision_log.jsonl").read_text(encoding="utf-8").strip())
    assert rec["ts"].endswith("+08:00"), f"未用北京时间: {rec['ts']}"


def test_legacy_utc_records_normalized_on_read(tmp_path):
    """历史 UTC 记录读出来要转成北京时间, 否则新旧两批差 8 小时并存。"""
    p = tmp_path / "decision_log.jsonl"
    p.write_text(json.dumps({
        "id": "old1", "ts": "2026-07-29T03:30:00+00:00",
        "model_id": "m1", "code": "600000", "decision": "bought"}) + "\n", encoding="utf-8")
    out = read_decisions(tmp_path)
    assert out["items"][0]["ts"].startswith("2026-07-29T11:30"), out["items"][0]["ts"]


def test_date_filter_uses_beijing_date(tmp_path):
    """北京时间 0-8 点的记录, 按 UTC 会被算到前一天 —— 筛选必须在归一之后。"""
    p = tmp_path / "decision_log.jsonl"

    p.write_text(json.dumps({
        "id": "x", "ts": "2026-07-28T23:30:00+00:00",
        "model_id": "m1", "code": "600000", "decision": "bought"}) + "\n", encoding="utf-8")
    assert read_decisions(tmp_path, date="2026-07-29")["total"] == 1, "应算作北京时间 7/29"
    assert read_decisions(tmp_path, date="2026-07-28")["total"] == 0, "不该算作 7/28"


def test_to_cn_edge_cases():
    assert _to_cn("") == ""
    assert _to_cn("不是时间") == "不是时间"
    assert _to_cn("2026-07-29T11:30:00") == "2026-07-29T11:30:00"
    assert _to_cn("2026-07-29T11:30:00+08:00").startswith("2026-07-29T11:30")


def test_daily_stats_splits_by_model(tmp_path):

    p = tmp_path / "decision_log.jsonl"
    rows = [
        {"id": "1", "ts": "2026-07-29T01:30:00+00:00", "model_id": "mA",
         "model_name": "GBDT盘中", "model_kind": "gbdt", "decision": "bought"},
        {"id": "2", "ts": "2026-07-29T02:00:00+00:00", "model_id": "mA",
         "model_name": "GBDT盘中", "model_kind": "gbdt", "decision": "rejected"},
        {"id": "3", "ts": "2026-07-29T02:10:00+00:00", "model_id": "mB",
         "model_name": "神经网络", "model_kind": "bar_nn", "decision": "bought"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    st = daily_stats(tmp_path, days=30)
    assert st["days"] == ["2026-07-29"], st["days"]
    assert len(st["models"]) == 2, "两个模型应各占一条系列"
    by_id = {m["model_id"]: m for m in st["models"]}


    assert by_id["mA"]["total"] == [2]
    assert by_id["mA"]["by_decision"]["bought"] == [1]
    assert by_id["mA"]["by_decision"]["rejected"] == [1]
    assert by_id["mB"]["by_decision"]["bought"] == [1]


def test_daily_stats_skips_models_without_decisions(tmp_path):
    """窗口内没决策的模型不该占图例(否则图例一堆空系列)。"""
    p = tmp_path / "decision_log.jsonl"
    p.write_text(json.dumps({
        "id": "1", "ts": "2020-01-01T01:00:00+00:00", "model_id": "old",
        "model_name": "很久以前", "decision": "bought"}) + "\n", encoding="utf-8")
    st = daily_stats(tmp_path, days=1)
    assert all(sum(m["total"]) > 0 for m in st["models"])
