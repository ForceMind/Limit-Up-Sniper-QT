'strategy_cache.py 并发写回归'
from __future__ import annotations

import threading
import time

from app.services import strategy_cache


def test_two_racing_writes_do_not_lose_either_ever_matched(tmp_path, monkeypatch):
    """同一天内两次并发 write_cache, 双方各自命中的 symbol 都必须留在 today_ever_matched 里。"""
    a_reading = threading.Event()
    b_may_finish = threading.Event()
    orig_read_cache = strategy_cache.read_cache
    calls = {"n": 0}

    def hooked_read_cache(data_dir):
        result = orig_read_cache(data_dir)
        calls["n"] += 1
        if calls["n"] == 1:
            a_reading.set()
            assert b_may_finish.wait(timeout=5), "主线程没有及时放行"
        return result

    monkeypatch.setattr(strategy_cache, "read_cache", hooked_read_cache)

    as_of = "2026-09-02"
    results_a = {"strat1": {"total": 1, "as_of": as_of,
                             "rows": [{"symbol": "AAA", "price": 10.0}]}}
    results_b = {"strat1": {"total": 1, "as_of": as_of,
                             "rows": [{"symbol": "BBB", "price": 20.0}]}}

    def write_a():
        strategy_cache.write_cache(tmp_path, as_of, results_a)

    t = threading.Thread(target=write_a)
    t.start()
    assert a_reading.wait(timeout=5), "线程A没有在预期时间内进入读取阶段"

    def write_b():
        strategy_cache.write_cache(tmp_path, as_of, results_b)

    b = threading.Thread(target=write_b)
    b.start()
    time.sleep(0.3)
    b_finished_before_a_released = not b.is_alive()

    b_may_finish.set()
    t.join(timeout=5)
    b.join(timeout=5)

    assert not b_finished_before_a_released, (
        "write_cache 没有互斥 —— B 在 A 持锁读取期间就完整跑完了(单策略更新与全量run_all能互相踩)")

    final = strategy_cache.read_cache(tmp_path)
    assert final is not None
    matched = set(final["today_ever_matched"].get("strat1", []))
    assert matched == {"AAA", "BBB"}, f"丢更新: today_ever_matched 应含 AAA/BBB, 实际 {matched}"
    ever_rows = final["today_ever_rows"].get("strat1", {})
    assert set(ever_rows.keys()) == {"AAA", "BBB"}, f"today_ever_rows 丢更新: {set(ever_rows.keys())}"
