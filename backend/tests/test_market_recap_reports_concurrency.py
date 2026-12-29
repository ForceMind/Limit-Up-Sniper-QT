'market_recap_reports.py 并发写回归'
from __future__ import annotations

import threading
import time

import pytest

from app.services import market_recap_reports as mrr


@pytest.fixture(autouse=True)
def _tmp_data_dir(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    yield


def test_two_racing_saves_do_not_lose_either(monkeypatch):
    """定时复盘与手动保存并发落盘时, save_report 必须互斥, 两条都不能丢。"""
    a_reading = threading.Event()
    b_may_finish = threading.Event()
    orig_list_reports = mrr.list_reports
    calls = {"n": 0}

    def hooked_list_reports():
        result = orig_list_reports()
        calls["n"] += 1
        if calls["n"] == 1:
            a_reading.set()
            assert b_may_finish.wait(timeout=5), "主线程没有及时放行"
        return result

    monkeypatch.setattr(mrr, "list_reports", hooked_list_reports)

    result: dict = {}

    def save_a():
        result["a"] = mrr.save_report({"as_of": "2026-09-01", "content": "复盘A", "summary": "A"})

    t = threading.Thread(target=save_a)
    t.start()
    assert a_reading.wait(timeout=5), "线程A没有在预期时间内进入读取阶段"

    def save_b():
        result["b"] = mrr.save_report({"as_of": "2026-09-02", "content": "复盘B", "summary": "B"})

    b = threading.Thread(target=save_b)
    b.start()
    time.sleep(0.3)
    b_finished_before_a_released = not b.is_alive()

    b_may_finish.set()
    t.join(timeout=5)
    b.join(timeout=5)

    assert not b_finished_before_a_released, (
        "save_report 没有互斥 —— B 在 A 持锁读取期间就完整跑完了(定时复盘与手动保存能互相踩)")

    final = mrr.list_reports()
    as_ofs = {r["as_of"] for r in final}
    assert as_ofs == {"2026-09-01", "2026-09-02"}, f"丢更新: 应有两条复盘, 实际只剩 {as_ofs}"


def test_save_report_id_unique_even_same_millisecond(monkeypatch):
    """id 只靠毫秒时间戳(无 symbol/uuid 区分), 同一毫秒内两次保存必须不撞 id。"""
    monkeypatch.setattr(mrr.time, "time", lambda: 1700000000.456)
    r1 = mrr.save_report({"as_of": "2026-09-01", "content": "第一条", "summary": "s1"})
    r2 = mrr.save_report({"as_of": "2026-09-01", "content": "第二条", "summary": "s2"})
    assert r1["id"] != r2["id"], f"同毫秒生成了相同 id: {r1['id']}"
