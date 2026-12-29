import json
import time

import pytest

from app.services import alert_store, control_store


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    control_store.reset_connections_for_tests()


    monkeypatch.setattr(control_store, "_enabled", {})
    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    yield
    control_store.reset_connections_for_tests()


def _ev(i: int, source="monitor", type_="breakout", ago_days: float = 0.0):
    return {"ts": int((time.time() - ago_days * 86400) * 1000),
            "rule_id": f"r{i}", "source": source, "type": type_,
            "message": f"告警{i}"}


def test_default_still_writes_jsonl(tmp_path):
    alert_store.append(tmp_path, _ev(1))
    p = tmp_path / "user_data" / "alerts.jsonl"
    assert p.exists() and json.loads(p.read_text(encoding="utf-8").strip())["rule_id"] == "r1"


def test_sqlite_backend_writes_db_not_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append(tmp_path, _ev(1))
    assert not (tmp_path / "user_data" / "alerts.jsonl").exists()
    got = alert_store.list_recent(tmp_path)
    assert len(got) == 1 and got[0]["rule_id"] == "r1"


def test_two_backends_return_same_records(tmp_path, monkeypatch):
    """双后端等价: 同一批事件, 两边读回来的内容与顺序一致。"""
    evs = [_ev(i) for i in range(5)]

    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    alert_store.append_many(tmp_path / "j", evs)
    a = alert_store.list_recent(tmp_path / "j")

    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path / "s", evs)
    b = alert_store.list_recent(tmp_path / "s")

    assert [x["rule_id"] for x in a] == [x["rule_id"] for x in b]


def test_sqlite_orders_desc_and_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    base = int(time.time() * 1000)
    alert_store.append_many(tmp_path, [
        {**_ev(i), "ts": base + i * 1000} for i in range(5)])
    got = alert_store.list_recent(tmp_path, days=36500, limit=2)
    assert len(got) == 2
    assert got[0]["ts"] > got[1]["ts"], "必须时间倒序"


def test_sqlite_filters_by_source_and_type(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path, [
        _ev(1, source="monitor", type_="a"),
        _ev(2, source="depth", type_="a"),
        _ev(3, source="monitor", type_="b"),
    ])
    assert len(alert_store.list_recent(tmp_path, source="monitor")) == 2
    assert len(alert_store.list_recent(tmp_path, type="a")) == 2
    assert len(alert_store.list_recent(tmp_path, source="depth", type="a")) == 1


def test_sqlite_drops_records_older_than_max_days(tmp_path, monkeypatch):
    """保留策略必须与 JSONL 一致(近 MAX_DAYS 天)。"""
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path, [_ev(1, ago_days=alert_store.MAX_DAYS + 3),
                                       _ev(2, ago_days=0)])
    got = alert_store.list_recent(tmp_path, days=36500)
    assert [g["rule_id"] for g in got] == ["r2"], "过期记录应在写入时被清掉"


def test_sqlite_caps_total_records(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    monkeypatch.setattr(alert_store, "MAX_RECORDS", 10)
    base = int(time.time() * 1000)
    alert_store.append_many(tmp_path, [{**_ev(i), "ts": base + i}
                                       for i in range(25)])
    got = alert_store.list_recent(tmp_path, days=36500, limit=1000)
    assert len(got) == 10, f"上限没生效: {len(got)}"


def test_sqlite_count_matches_written_records(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path, [_ev(i) for i in range(3)])
    assert alert_store.count(tmp_path) == 3
    assert not (tmp_path / "user_data" / "alerts.jsonl").exists()


def test_sqlite_clear_removes_all_and_returns_prior_count(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path, [_ev(i) for i in range(4)])
    n = alert_store.clear(tmp_path)
    assert n == 4
    assert alert_store.count(tmp_path) == 0
    assert alert_store.list_recent(tmp_path, days=36500) == []


def test_sqlite_delete_one_removes_matching_and_keeps_others(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    base = int(time.time() * 1000)
    alert_store.append_many(tmp_path, [{**_ev(i), "ts": base + i} for i in range(3)])
    assert alert_store.delete_one(tmp_path, base + 1) is True
    remaining = {g["rule_id"] for g in alert_store.list_recent(tmp_path, days=36500)}
    assert remaining == {"r0", "r2"}
    assert alert_store.count(tmp_path) == 2


def test_sqlite_delete_one_returns_false_when_ts_not_found(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append(tmp_path, _ev(1))
    assert alert_store.delete_one(tmp_path, 999999999) is False


def test_mutation_count_clear_delete_without_sqlite_branch_hit_empty_jsonl(tmp_path, monkeypatch):

    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    alert_store.append_many(tmp_path, [_ev(i) for i in range(3)])
    assert len(alert_store.list_recent(tmp_path, days=36500)) == 3


    orig_count, orig_clear, orig_delete = (
        alert_store._sql_count, alert_store._sql_clear, alert_store._sql_delete_one)
    try:
        alert_store._sql_count = lambda dd: None
        alert_store._sql_clear = lambda dd: None
        alert_store._sql_delete_one = lambda dd, ts: None
        assert alert_store.count(tmp_path) == 0, "还原的修复前实现必须复现假0, 否则本用例没测到点子上"
        assert alert_store.clear(tmp_path) == 0
        assert alert_store.delete_one(tmp_path, int(time.time() * 1000)) is False
    finally:
        alert_store._sql_count, alert_store._sql_clear, alert_store._sql_delete_one = (
            orig_count, orig_clear, orig_delete)

    assert alert_store.count(tmp_path) == 3, "修复后的真实实现必须挡住这个假象"


def test_falls_back_to_jsonl_when_db_unavailable(tmp_path, monkeypatch):
    """SQLite 写不成必须回落 JSONL —— 告警丢了用户就永远看不到那次触发。"""
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")

    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    alert_store.append(tmp_path, _ev(1))
    p = tmp_path / "user_data" / "alerts.jsonl"
    assert p.exists(), "库不可用时没有回落 JSONL, 告警被丢了"


def test_read_falls_back_to_jsonl_when_db_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    alert_store.append(tmp_path, _ev(1))
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    assert len(alert_store.list_recent(tmp_path)) == 1, "读也要能回落"


def test_mutation_no_fallback_loses_alerts(tmp_path, monkeypatch):
    """变异: 写失败直接 return(不回落)→ 告警丢失, 证明回落分支不是摆设。"""
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    monkeypatch.setattr(alert_store, "_sql_append", lambda dd, evs: True)
    alert_store.append(tmp_path, _ev(1))
    assert not (tmp_path / "user_data" / "alerts.jsonl").exists()
    assert alert_store.list_recent(tmp_path) == [], "变异下告警确实丢了(预期)"


def test_mutation_retention_removed_keeps_stale(tmp_path, monkeypatch):
    """变异: 不做过期清理 → 老记录留下来, 与 JSONL 口径不一致。"""
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    old = alert_store.MAX_DAYS
    try:
        monkeypatch.setattr(alert_store, "MAX_DAYS", 36500)
        alert_store.append_many(tmp_path, [_ev(1, ago_days=old + 3)])
        assert len(alert_store.list_recent(tmp_path, days=36500)) == 1
    finally:
        pass
