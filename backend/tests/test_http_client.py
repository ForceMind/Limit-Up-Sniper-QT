import urllib.error
import urllib.request

import pytest

from app.data_providers import http_client
from app.data_providers.http_client import (
    HttpSource,
    RateLimiter,
    RateLimitTimeout,
    SourceError,
    SourceOpenError,
)


class FakeClock:
    """可手动推进的单调时钟; sleep 只推进时间不真等。"""

    def __init__(self) -> None:
        self.t = 1000.0

    def time(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s

    def advance(self, s: float) -> None:
        self.t += s


class FakeResp:
    def __init__(self, body: bytes):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _src(clock: FakeClock, rpm: int = 600) -> HttpSource:
    return HttpSource("t", rpm=rpm, timeout=5.0,
                      time_fn=clock.time, sleep_fn=clock.sleep, register=False)


def test_bucket_blocks_beyond_burst_capacity():
    """容量=rpm/10; 用尽突发额度后必须等补充, 拿不到就超时返回 False。"""
    c = FakeClock()
    rl = RateLimiter(600, time_fn=c.time, sleep_fn=c.sleep)
    for _ in range(60):
        assert rl.acquire(timeout_s=0.0) is True

    assert rl.acquire(timeout_s=0.0) is False

    c.advance(1.0)
    assert rl.acquire(timeout_s=0.0) is True


def test_bucket_refills_at_rpm_rate():
    c = FakeClock()
    rl = RateLimiter(600, time_fn=c.time, sleep_fn=c.sleep)
    for _ in range(60):
        rl.acquire(timeout_s=0.0)
    c.advance(6.0)
    got = sum(1 for _ in range(60) if rl.acquire(timeout_s=0.0))
    assert got == 60


def test_used_last_minute_counts_and_expires():
    c = FakeClock()
    rl = RateLimiter(6000, time_fn=c.time, sleep_fn=c.sleep)
    for _ in range(5):
        rl.acquire(timeout_s=0.0)
    assert rl.used_last_minute() == 5
    c.advance(61.0)
    assert rl.used_last_minute() == 0


def test_source_raises_rate_limit_timeout_not_bypass(monkeypatch):
    """限速拿不到令牌必须失败, 绝不硬闯(fail-closed)。"""
    c = FakeClock()
    s = _src(c, rpm=10)
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0: calls.append(1) or FakeResp(b"{}"))
    for _ in range(10):
        s.get_json("http://x")

    before = len(calls)
    with pytest.raises(RateLimitTimeout):
        s.get_json("http://x", timeout=0.0)
    assert len(calls) == before


def test_retry_then_success_counts_retries(monkeypatch):
    c = FakeClock()
    s = _src(c)
    attempts = {"n": 0}

    def _flaky(req, timeout=0):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise urllib.error.URLError("网络抖动")
        return FakeResp(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", _flaky)
    assert s.get_json("http://x") == {"ok": 1}
    assert attempts["n"] == 3
    assert s.stats()["retries"] == 2


def test_retry_backoff_is_exponential():
    c = FakeClock()
    s = _src(c)
    t0 = c.t
    import unittest.mock as m
    with m.patch.object(urllib.request, "urlopen",
                        side_effect=urllib.error.URLError("断")):
        with pytest.raises(SourceError):
            s.get_json("http://x")

    assert c.t - t0 == pytest.approx(2.0)


def test_4xx_not_retried_and_not_counted_as_breaker_failure(monkeypatch):
    """4xx 证明上游活着: 不重试、不喂熔断(否则 license 配错会伪装成上游故障)。"""
    c = FakeClock()
    s = _src(c)
    calls = {"n": 0}

    def _forbidden(req, timeout=0):
        calls["n"] += 1
        raise urllib.error.HTTPError("http://x", 403, "Forbidden", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden)
    with pytest.raises(SourceError):
        s.get_json("http://x")
    assert calls["n"] == 1
    assert s.stats()["breaker_state"] == "closed"
    assert s.stats()["http_4xx"] == 1


def test_5xx_is_retried(monkeypatch):
    c = FakeClock()
    s = _src(c)
    calls = {"n": 0}

    def _boom(req, timeout=0):
        calls["n"] += 1
        raise urllib.error.HTTPError("http://x", 502, "Bad Gateway", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    with pytest.raises(SourceError):
        s.get_json("http://x")
    assert calls["n"] == 3


def test_breaker_opens_after_threshold_and_short_circuits(monkeypatch):
    c = FakeClock()
    s = _src(c, rpm=6000)
    calls = {"n": 0}

    def _down(req, timeout=0):
        calls["n"] += 1
        raise urllib.error.URLError("上游挂了")

    monkeypatch.setattr(urllib.request, "urlopen", _down)

    for _ in range(3):
        with pytest.raises(SourceError):
            s.get_json("http://x")
    assert s.stats()["breaker_state"] == "open"

    hits_before = calls["n"]
    with pytest.raises(SourceOpenError):
        s.get_json("http://x")
    assert calls["n"] == hits_before


def test_breaker_half_open_probe_recovers(monkeypatch):
    c = FakeClock()
    s = _src(c, rpm=6000)
    mode = {"down": True}

    def _flip(req, timeout=0):
        if mode["down"]:
            raise urllib.error.URLError("挂")
        return FakeResp(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", _flip)
    for _ in range(3):
        with pytest.raises(SourceError):
            s.get_json("http://x")
    assert s.stats()["breaker_state"] == "open"

    c.advance(31.0)
    mode["down"] = False
    assert s.get_json("http://x") == {"ok": 1}
    assert s.stats()["breaker_state"] == "closed"


def test_half_open_probe_rate_limit_timeout_does_not_stick_breaker(monkeypatch):

    c = FakeClock()
    s = _src(c, rpm=6000)
    mode = {"limiter_ok": True, "upstream_ok": False}

    def _upstream(req, timeout=0):
        if mode["upstream_ok"]:
            return FakeResp(b'{"ok": 1}')
        raise urllib.error.URLError("挂")

    monkeypatch.setattr(urllib.request, "urlopen", _upstream)

    real_acquire = s._limiter.acquire

    def _acquire(timeout_s=0.0):
        if not mode["limiter_ok"]:
            return False
        return real_acquire(timeout_s=timeout_s)

    monkeypatch.setattr(s._limiter, "acquire", _acquire)


    for _ in range(3):
        with pytest.raises(SourceError):
            s.get_json("http://x")
    assert s.stats()["breaker_state"] == "open"

    c.advance(31.0)


    mode["limiter_ok"] = False
    with pytest.raises(RateLimitTimeout):
        s.get_json("http://x", timeout=0.0)


    assert s._breaker.state == "open"


    mode["limiter_ok"] = True
    mode["upstream_ok"] = True
    c.advance(31.0)
    assert s.get_json("http://x") == {"ok": 1}
    assert s.stats()["breaker_state"] == "closed"


def test_breaker_isolated_per_source():
    """多源兜底的前提: 一个源熔断不能株连另一个源。"""
    c = FakeClock()
    a, b = _src(c), _src(c)
    for _ in range(8):
        a._breaker.record_failure()
    assert a._breaker.state == "open"
    assert b._breaker.state == "closed"


def test_non_json_body_is_error_not_silent(monkeypatch):
    """网关 HTML 错误页不能被当成正常空结果放过去。"""
    c = FakeClock()
    s = _src(c)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0: FakeResp(b"<html>502</html>"))
    with pytest.raises(SourceError):
        s.get_json("http://x")


def test_biying_swallow_is_counted(monkeypatch):
    """吞成空可以(保持调用方契约), 不留痕不行 —— 静默回退就是撒谎。"""
    from app.data_providers import biying_provider as bp

    monkeypatch.setattr(bp, "_http_get_json",
                        lambda *a, **k: (_ for _ in ()).throw(SourceError("挂")))
    p = bp.BiyingProvider()
    monkeypatch.setattr(type(p), "license", property(lambda self: "fake-lic"))

    before = bp.degraded_counts().get("get_sector_tree", 0)
    assert p.get_sector_tree() == []
    assert bp.degraded_counts()["get_sector_tree"] == before + 1


def test_registry_stats_are_real_not_constants():
    """状态接口的数字必须来自真计数器。"""
    c = FakeClock()
    s = HttpSource("probe-src", rpm=100, time_fn=c.time, sleep_fn=c.sleep)
    st = http_client.all_stats()
    assert "probe-src" in st
    assert st["probe-src"]["rpm_limit"] == 100
    assert st["probe-src"]["breaker_state"] == s._breaker.state


def test_mutation_no_limiter_breaks_quota_assertion(monkeypatch):
    """变异: 令牌桶恒放行 → "拿不到令牌必须失败"的断言应当失败。"""
    c = FakeClock()
    s = _src(c, rpm=10)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0: FakeResp(b"{}"))
    monkeypatch.setattr(s._limiter, "acquire", lambda timeout_s=0.0: True)
    for _ in range(30):
        s.get_json("http://x")


    fenced = False
    try:
        s.get_json("http://x", timeout=0.0)
    except RateLimitTimeout:
        fenced = True
    assert fenced is False


def test_mutation_no_breaker_keeps_hammering(monkeypatch):
    """变异: 熔断器恒放行 → "熔断后不打网络"的断言应当失败。"""
    c = FakeClock()
    s = _src(c, rpm=6000)
    calls = {"n": 0}

    def _down(req, timeout=0):
        calls["n"] += 1
        raise urllib.error.URLError("挂")

    monkeypatch.setattr(urllib.request, "urlopen", _down)
    monkeypatch.setattr(s._breaker, "allow", lambda: True)
    for _ in range(3):
        with pytest.raises(SourceError):
            s.get_json("http://x")
    hits_before = calls["n"]
    with pytest.raises(SourceError):
        s.get_json("http://x")
    assert calls["n"] > hits_before


def test_mutation_no_retry_fails_flaky_case(monkeypatch):
    """变异: retries=0 → "抖动后自愈"的断言应当失败。"""
    c = FakeClock()
    s = _src(c)
    attempts = {"n": 0}

    def _flaky(req, timeout=0):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise urllib.error.URLError("抖")
        return FakeResp(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", _flaky)
    with pytest.raises(SourceError):
        s.get_json("http://x", retries=0)
