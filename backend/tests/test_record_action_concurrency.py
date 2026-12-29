'`record_action` outbox 追加的并发安全(缺陷2)'
from __future__ import annotations

import json
import threading
import time

import pytest

from app.services import control_store as cs
from app.services import model_runner as mr


@pytest.fixture(autouse=True)
def _reset_conn():
    """影子库连接是进程内共享缓存, 按 tmp_path 隔离(否则跨测试串 DB)。"""
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


class _Tracker:
    """记录同时处于临界区(open→close)的线程数峰值。"""

    def __init__(self) -> None:
        self.cur = 0
        self.peak = 0
        self._lk = threading.Lock()

    def enter(self) -> None:
        with self._lk:
            self.cur += 1
            self.peak = max(self.peak, self.cur)

    def exit(self) -> None:
        with self._lk:
            self.cur -= 1


class _SpyFile:
    def __init__(self, f, tracker):
        self._f, self._t = f, tracker

    def write(self, s):
        time.sleep(0.02)
        return self._f.write(s)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            return self._f.__exit__(*exc)
        finally:
            self._t.exit()


class _SpyPath:
    def __init__(self, real, tracker):
        self._real, self._t = real, tracker

    def open(self, *a, **kw):
        self._t.enter()
        return _SpyFile(self._real.open(*a, **kw), self._t)


def test_record_action_is_serialized_per_model(tmp_path, monkeypatch):
    """同一模型的 outbox 追加必须互斥 —— 临界区内同时只能有一个线程。"""
    tracker = _Tracker()
    real = mr._actions_path

    monkeypatch.setattr(mr, "_actions_path",
                        lambda dd, mid: _SpyPath(real(dd, mid), tracker))

    def worker(i: int) -> None:
        mr.record_action(tmp_path, "m_lock", {"date": "2026-08-02", "side": "BUY",
                                              "code": "600000", "price": 10.0,
                                              "qty": 100, "action_id": f"a{i}"})

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=10)

    assert tracker.peak == 1, f"outbox 追加没有互斥, 峰值并发 {tracker.peak} 个线程"


def test_record_action_loses_no_line_under_concurrency(tmp_path):

    n_threads, per_thread = 8, 300

    def worker(tid: int) -> None:
        for i in range(per_thread):
            mr.record_action(tmp_path, "m_stress",
                             {"date": "2026-08-02", "side": "BUY", "code": "600000",
                              "price": 10.0, "qty": 100, "action_id": f"t{tid}_{i}"})

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=120)

    p = tmp_path / "model_actions" / "m_stress.jsonl"
    lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    ids = set()
    corrupt = 0
    for ln in lines:
        try:
            ids.add(json.loads(ln)["action_id"])
        except Exception:
            corrupt += 1
    expect = n_threads * per_thread
    assert corrupt == 0, f"{corrupt} 行损坏"
    assert len(ids) == expect, f"丢了 {expect - len(ids)} 条(共 {len(lines)} 行)"
