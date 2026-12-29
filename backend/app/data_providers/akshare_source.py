'AKShare 源的限速 + 重试 + 熔断外壳: 把 http_client 的三件套套在任意可调用对象上'
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from app.data_providers.http_client import (
    CircuitBreaker,
    RateLimiter,
    RateLimitTimeout,
    SourceError,
    SourceOpenError,
    _register,
    failure_kind,
)

logger = logging.getLogger(__name__)

RPM_ENV = "AKSHARE_RPM"


DEFAULT_RPM = 30


def rpm_from_env(default: int = DEFAULT_RPM) -> int:
    """读 ``AKSHARE_RPM``。缺省或非法值回到 default(非法值打 warning, 不静默)。"""
    raw = os.getenv(RPM_ENV)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning("%s=%r 不是整数, 改用缺省 %d", RPM_ENV, raw, default)
        return default
    if value < 1:
        logger.warning("%s=%r 小于 1, 改用缺省 %d", RPM_ENV, raw, default)
        return default
    return value


class CallSource:
    """一个上游源 = 限速器 + 熔断器 + 计数器, 保护任意可调用对象。"""

    def __init__(self, name: str, rpm: int, *, acquire_timeout_s: float = 30.0,
                 backoff_base_s: float = 0.5, breaker: CircuitBreaker | None = None,
                 time_fn: Callable[[], float] = time.monotonic,
                 sleep_fn: Callable[[float], None] = time.sleep,
                 register: bool = True) -> None:
        self.name = name
        self._acquire_timeout_s = acquire_timeout_s
        self._backoff_base_s = backoff_base_s
        self._limiter = RateLimiter(rpm, time_fn=time_fn, sleep_fn=sleep_fn)
        self._breaker = breaker or CircuitBreaker(time_fn=time_fn)
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {
            "requests": 0, "retries": 0, "errors": 0, "rate_limited": 0,
            "short_circuited": 0, "empty_results": 0,
        }
        if register:
            _register(self)     # type: ignore[arg-type]  # 注册表只用 .name / .stats()

    def _bump(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + n

    def call(self, fn: Callable[..., Any], *args: Any, retries: int = 2, **kw: Any) -> Any:
        '限速 → 熔断检查 → 调 fn; 抛异常则退避重试, 耗尽抛 ``SourceError``'
        last_exc: Exception | None = None
        for attempt in range(max(0, retries) + 1):
            if not self._breaker.allow():
                self._bump("short_circuited")
                raise SourceOpenError(f"{self.name} 熔断中(连续失败), 本次不调用上游")
            # 与 HttpSource._fetch_bytes 同理: 此刻观察到 half_open 说明本轮持有唯一探测名额,
            # 名额必须释放 —— 限速超时这种"没打到上游"的中途退出也不例外, 否则熔断永久短路。
            is_probe = self._breaker.state == "half_open"
            probe_resolved = not is_probe
            try:
                if not self._limiter.acquire(timeout_s=self._acquire_timeout_s):
                    self._bump("rate_limited")
                    raise RateLimitTimeout(
                        f"{self.name} 等限速令牌超时(配额 {self._limiter.rpm}/min)")
                self._bump("requests")
                try:
                    result = fn(*args, **kw)
                except Exception as e:
                    last_exc = e
                    self._bump(f"fail_{failure_kind(e)}")
                    self._breaker.record_failure()
                    probe_resolved = True
                else:
                    self._breaker.record_reachable()
                    probe_resolved = True
                    if _is_empty(result):
                        self._bump("empty_results")
                    return result
            finally:
                if is_probe and not probe_resolved:
                    self._breaker.record_failure()
            if attempt < retries:
                self._bump("retries")
                self._sleep(self._backoff_base_s * (3 ** attempt))
        self._bump("errors")
        raise SourceError(f"{self.name} 取数失败: {last_exc!r}") from last_exc

    def stats(self) -> dict:
        with self._lock:
            counts = dict(self._counts)
        counts.update({
            "source": self.name,
            "rpm_limit": self._limiter.rpm,
            "rpm_used_1min": self._limiter.used_last_minute(),
            "breaker_state": self._breaker.state,
        })
        return counts


def _is_empty(result: Any) -> bool:
    try:
        return len(result) == 0
    except TypeError:
        return result is None
