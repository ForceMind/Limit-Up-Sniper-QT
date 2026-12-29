from __future__ import annotations

import time

import polars as pl
import pytest

from app.data_providers import biying_provider as bp


class _FakeProvider(bp.BiyingProvider):
    """只替换 _history(网络层), 其余逻辑走真实代码。"""

    license = "test-license"

    def __init__(self, delay: float = 0.0, fail_syms: set[str] | None = None):
        self._delay = delay
        self._fail = fail_syms or set()
        self.calls: list[str] = []

    def _history(self, biying_symbol, level, st, et, fq="n", *, raise_on_error=False):


        if self._delay:
            time.sleep(self._delay)
        self.calls.append(biying_symbol)
        code = biying_symbol.split(".")[0]
        if code in self._fail:
            if raise_on_error:
                raise RuntimeError("必盈超时")
            return []
        return [{"t": "2026-07-28 10:30:00", "o": 10.0, "h": 10.5, "l": 9.9,
                 "c": 10.2, "v": 1000, "a": 10200.0}]


SYMS = [f"{i:06d}.SZ" for i in range(1, 41)]


def _fetch(provider) -> pl.DataFrame:
    return provider.get_minute(SYMS, None, None, "stock", freq="5m")


def test_concurrent_matches_serial(monkeypatch):
    """并发与串行结果必须逐行相同 —— 否则 live 与回测不可比。"""
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", 1)
    serial = _fetch(_FakeProvider())
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", 16)
    concurrent = _fetch(_FakeProvider())

    assert serial.height == concurrent.height == len(SYMS)
    assert serial.columns == concurrent.columns
    assert serial.equals(concurrent), "并发改变了数据内容或顺序"


def test_actually_runs_concurrently(monkeypatch):
    """40只 × 50ms: 串行需 ≥2s, 16并发应在 0.5s 内。"""
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", 16)
    t0 = time.perf_counter()
    df = _fetch(_FakeProvider(delay=0.05))
    elapsed = time.perf_counter() - t0

    assert df.height == len(SYMS)
    assert elapsed < 1.0, f"耗时 {elapsed:.2f}s, 未真正并发(串行约需 2s)"


def test_partial_failure_does_not_break_batch(monkeypatch):
    '单只失败只少那一只, 其余照常返回(覆盖率门在上游判定)'
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", 16)
    p = _FakeProvider(fail_syms={"000001", "000002", "000003"})
    df = _fetch(p)
    assert df.height == len(SYMS) - 3
    assert "000001" not in set(df["symbol"].to_list())
    assert p.last_failed_minute_symbols == ["000001.SZ", "000002.SZ", "000003.SZ"]


def test_all_symbols_requested_exactly_once(monkeypatch):
    """并发不能漏拉或重复拉(重复=白烧配额, 漏拉=覆盖率下降)。"""
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", 16)
    p = _FakeProvider()
    _fetch(p)
    assert sorted(p.calls) == sorted(f"{s.split('.')[0]}.{s.split('.')[1]}" for s in SYMS)
    assert len(p.calls) == len(set(p.calls)) == len(SYMS)


@pytest.mark.parametrize("workers", [1, 4, 16])
def test_single_symbol_path(monkeypatch, workers):
    """单只标的走串行短路, 不该为1个请求开线程池。"""
    monkeypatch.setattr(bp, "MINUTE_FETCH_WORKERS", workers)
    df = _FakeProvider().get_minute(["000001.SZ"], None, None, "stock", freq="5m")
    assert df.height == 1
