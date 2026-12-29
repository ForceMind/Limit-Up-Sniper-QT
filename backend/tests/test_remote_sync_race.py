from __future__ import annotations

import threading

import pytest

from app.api import remote


def test_claim_sync_atomic_single_winner():
    remote._SYNC_STATE["running"] = False
    wins = []
    barrier = threading.Barrier(64)

    def worker():
        barrier.wait()
        if remote._claim_sync():
            wins.append(1)

    ts = [threading.Thread(target=worker) for _ in range(64)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert len(wins) == 1, f"竞态: {len(wins)} 个线程同时占位"
    assert remote._SYNC_STATE["running"] is True
    remote._release_sync()
    assert remote._SYNC_STATE["running"] is False


def test_claim_then_release_cycle():
    remote._SYNC_STATE["running"] = False
    assert remote._claim_sync() is True
    assert remote._claim_sync() is False
    remote._release_sync()
    assert remote._claim_sync() is True
    remote._release_sync()


def test_start_worker_failure_releases_sync(monkeypatch):

    remote._SYNC_STATE["running"] = False
    assert remote._claim_sync() is True

    def boom(self):
        raise RuntimeError("thread start failed")
    monkeypatch.setattr(threading.Thread, "start", boom)

    with pytest.raises(RuntimeError):
        remote._start_sync_worker(lambda: None)

    assert remote._SYNC_STATE["running"] is False
    assert remote._claim_sync() is True
    remote._release_sync()
