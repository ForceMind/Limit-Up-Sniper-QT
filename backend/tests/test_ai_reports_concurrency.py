'ai_reports.py 并发写回归'
from __future__ import annotations

import threading
import time

import pytest

from app.services import ai_reports


@pytest.fixture(autouse=True)
def _tmp_data_dir(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    yield


def test_two_racing_saves_do_not_lose_either(monkeypatch):
    """save_report 必须互斥, 且两条并发保存的报告都不能丢。"""
    a_reading = threading.Event()
    b_may_finish = threading.Event()
    orig_list_reports = ai_reports.list_reports
    calls = {"n": 0}

    def hooked_list_reports():
        result = orig_list_reports()
        calls["n"] += 1
        if calls["n"] == 1:
            a_reading.set()
            assert b_may_finish.wait(timeout=5), "主线程没有及时放行 B"
        return result

    monkeypatch.setattr(ai_reports, "list_reports", hooked_list_reports)

    result: dict = {}

    def save_a():
        result["a"] = ai_reports.save_report({"symbol": "600519.SH", "content": "报告A"})

    t = threading.Thread(target=save_a)
    t.start()
    assert a_reading.wait(timeout=5), "线程A没有在预期时间内进入读取阶段"

    def save_b():
        result["b"] = ai_reports.save_report({"symbol": "000001.SZ", "content": "报告B"})

    b = threading.Thread(target=save_b)
    b.start()
    time.sleep(0.3)
    b_finished_before_a_released = not b.is_alive()

    b_may_finish.set()
    t.join(timeout=5)
    b.join(timeout=5)

    assert not b_finished_before_a_released, (
        "save_report 没有互斥 —— B 在 A 持锁读取期间就完整跑完了(读-改-写窗口未被串行化)")

    final = ai_reports.list_reports()
    symbols = {r["symbol"] for r in final}
    assert symbols == {"600519.SH", "000001.SZ"}, f"丢更新: 应有两条报告, 实际只剩 {symbols}"


def test_delete_during_concurrent_save_is_consistent(monkeypatch):
    """delete_report 与 save_report 共用同一把锁, 交错时不能产生"删了又被写回"的复活。"""
    ai_reports.save_report({"id": "rpt_keep", "symbol": "300750.SZ", "content": "保留"})
    target = ai_reports.save_report({"symbol": "600000.SH", "content": "待删"})

    delete_may_start = threading.Event()
    save_may_finish = threading.Event()
    orig_list_reports = ai_reports.list_reports
    calls = {"n": 0}

    def hooked_list_reports():
        result = orig_list_reports()
        calls["n"] += 1
        if calls["n"] == 1:
            delete_may_start.set()
            assert save_may_finish.wait(timeout=5)
        return result

    monkeypatch.setattr(ai_reports, "list_reports", hooked_list_reports)

    save_result: dict = {}

    def save_new():
        save_result["r"] = ai_reports.save_report({"symbol": "002415.SZ", "content": "新增"})

    t = threading.Thread(target=save_new)
    t.start()
    assert delete_may_start.wait(timeout=5)

    delete_result: dict = {}

    def do_delete():
        delete_result["ok"] = ai_reports.delete_report(target["id"])

    d = threading.Thread(target=do_delete)
    d.start()
    time.sleep(0.3)
    delete_finished_before_save_released = not d.is_alive()

    save_may_finish.set()
    t.join(timeout=5)
    d.join(timeout=5)

    assert not delete_finished_before_save_released, "delete_report 与 save_report 未互斥"
    assert delete_result["ok"] is True
    final_ids = {r["id"] for r in ai_reports.list_reports()}
    assert target["id"] not in final_ids, "报告被删除后又被并发保存写回复活了"
    assert "rpt_keep" in final_ids
    assert save_result["r"]["id"] in final_ids, "并发保存的新报告丢失"


def test_save_report_id_unique_even_same_symbol_same_millisecond(monkeypatch):
    """id 生成不能只靠"毫秒时间戳+symbol" —— 同标的同毫秒两次保存必须不撞 id。"""
    monkeypatch.setattr(ai_reports.time, "time", lambda: 1700000000.123)
    r1 = ai_reports.save_report({"symbol": "600519.SH", "content": "第一条"})
    r2 = ai_reports.save_report({"symbol": "600519.SH", "content": "第二条"})
    assert r1["id"] != r2["id"], f"同symbol同毫秒生成了相同 id: {r1['id']}"
