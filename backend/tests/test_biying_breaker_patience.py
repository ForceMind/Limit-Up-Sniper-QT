from __future__ import annotations

import pytest

from app.data_providers import biying_provider as bp
from app.data_providers import breaker_patience as bpat
from app.data_providers.http_client import SourceOpenError

ROW = [{"t": "2026-10-21", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10, "a": 100, "pc": 1}]


class _Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


@pytest.fixture
def clk(monkeypatch):
    c = _Clock()
    monkeypatch.setitem(bpat.state, "clock", c.now)
    monkeypatch.setitem(bpat.state, "sleep", c.sleep)
    monkeypatch.setitem(bpat.state, "giveup_until", 0.0)
    return c


def _prov(monkeypatch, behaviours):
    """behaviours: 每次 _history 调用依次的结果(列表=返回, Exception 实例=抛出)。"""
    p = bp.BiyingProvider()
    calls = []

    def fake(self, *a, **k):
        calls.append(a)
        b = behaviours[min(len(calls) - 1, len(behaviours) - 1)]
        if isinstance(b, Exception):
            raise b
        return b

    monkeypatch.setattr(bp.BiyingProvider, "_history", fake)
    return p, calls


def test_waits_out_breaker_then_succeeds_and_is_not_marked_failed(clk, monkeypatch):
    p, calls = _prov(monkeypatch, [SourceOpenError("open"), SourceOpenError("open"), ROW])
    df, failed = p._daily_one("600000.SH", "20261021", "20261021", "stock")
    assert failed is False and df is not None and df.height == 1
    assert len(calls) == 3 and clk.slept == [31.0, 31.0], "必须等过熔断冷却(30s)再试"


def test_gives_up_after_budget_and_then_fails_fast(clk, monkeypatch):
    p, calls = _prov(monkeypatch, [SourceOpenError("open")])
    _df, failed = p._daily_one("600000.SH", "20261021", "20261021", "stock")
    assert failed is True
    assert sum(clk.slept) <= bpat.PATIENCE_BUDGET_S + 31, "上游确实故障时不能无限等"
    waited = len(clk.slept)
    _df, failed2 = p._daily_one("600001.SH", "20261021", "20261021", "stock")
    assert failed2 is True and len(clk.slept) == waited, "放弃窗口内后续标的直接失败, 不再各等一轮"


def test_ordinary_errors_fail_immediately_without_waiting(clk, monkeypatch):
    p, calls = _prov(monkeypatch, [RuntimeError("503")])
    _df, failed = p._daily_one("600000.SH", "20261021", "20261021", "stock")
    assert failed is True and clk.slept == [] and len(calls) == 1, (
        "只有熔断短路才等; 普通失败照旧立刻记失败"
    )


def test_retry_rounds_clear_the_giveup_window(monkeypatch):
    """放弃窗口(300s)长于失败标的的重试等待(60s): 不在每轮重试前清掉, 重试会在窗口内瞬间全部失败。"""
    import polars as pl

    from app.services import daily_sync_guard as g

    monkeypatch.setitem(bpat.state, "giveup_until", 10**9)
    seen = []

    class _P:
        last_failed_symbols = []

        def get_daily(self, chunk, start, end, asset_type):
            seen.append(bpat.state["giveup_until"])
            return pl.DataFrame({"symbol": chunk})

    got, still = g.retry_failed(
        _P(), ["000001.SZ"], None, None, "stock", 50, rounds=1, wait=0, sleep=lambda s: None
    )
    assert seen == [0.0], "每轮重试开始前必须清掉放弃窗口"
    assert still == []


def test_failure_kinds_are_counted_by_type():
    import urllib.error

    from app.data_providers.http_client import failure_kind

    assert failure_kind(urllib.error.HTTPError("u", 503, "x", {}, None)) == "http503"
    assert failure_kind(TimeoutError("timed out")) == "timeout"
    assert (
        failure_kind(
            OSError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")
        )
        == "ssl"
    )
    assert failure_kind(ConnectionResetError("x")) == "ConnectionResetError"


def test_recent_failures_record_symbol_path_but_never_the_license():
    """排查"哪些标的 503"要有记录, 但必盈把证书放在路径末段: 记录里绝不能出现证书。"""
    from app.data_providers.http_client import HttpSource
    src = HttpSource("t-fail", rpm=6000, register=False)
    secret = "SECRET-LICENSE-1234"
    url = f"https://api.biyingapi.com/hsstock/history/600001.SH/5/n/{secret}?st=20261023&et=20261024&lt=100000"
    import urllib.error
    src._note_failure(url, urllib.error.HTTPError(url, 503, "x", {}, None))
    st = src.stats()
    rec = st["recent_failures"][-1]
    assert rec["kind"] == "http503" and rec["path"] == "/hsstock/history/600001.SH/5/n"
    assert secret not in repr(st), "证书不能进入任何统计输出"
    assert st["fail_http503"] == 1
