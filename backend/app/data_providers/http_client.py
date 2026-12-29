from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)

# 熔断参数(全源统一; 需要分源再拆)
_BREAKER_THRESHOLD = 8      # 连续传输层失败次数
_BREAKER_COOLDOWN = 30.0    # open 冷却秒数, 之后放一个探测


def failure_kind(e: BaseException) -> str:
    """把传输层失败归成几类, 用于 `fail_<kind>` 计数 —— 熔断告警刷屏时日志缓冲只剩短路记录, 最初的错误类型必须另存。"""
    if isinstance(e, urllib.error.HTTPError):
        return f"http{e.code}"
    text = repr(e)
    if isinstance(e, TimeoutError) or "timed out" in text:
        return "timeout"
    if "SSL" in text or "EOF occurred" in text:
        return "ssl"
    return type(e).__name__


class SourceError(Exception):
    """本模块抛出的取数失败基类(调用方按"这次没拿到"处理)。"""


class SourceOpenError(SourceError):
    """熔断器 open: 上游连续失败中, 本次直接短路不打网络。"""


class RateLimitTimeout(SourceError):
    """等令牌超时: 本次放弃(不硬闯配额)。"""


class RateLimiter:
    """令牌桶。

    容量(突发额度)取 ``rpm/10``(最小 10): 允许并发批量瞬时发车, 又不至于
    在窗口边界攒出 2×rpm 的尖峰。补充速率 rpm/60 每秒。
    """

    def __init__(self, rpm: int, *, time_fn=time.monotonic, sleep_fn=time.sleep) -> None:
        self._rpm = max(1, int(rpm))
        self._capacity = max(10.0, self._rpm / 10.0)
        self._tokens = self._capacity
        self._rate = self._rpm / 60.0
        self._time = time_fn
        self._sleep = sleep_fn
        self._updated = time_fn()
        self._lock = threading.Lock()
        # 近 60 秒实际用量(60 个 1 秒桶, O(1) 维护, 供状态接口如实外显)
        self._buckets = [0] * 60
        self._bucket_idx = int(self._time()) % 60
        self._bucket_stamp = int(self._time())

    @property
    def rpm(self) -> int:
        return self._rpm

    def _refill_locked(self) -> None:
        now = self._time()
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._updated = now

    def _record_use_locked(self) -> None:
        now_s = int(self._time())
        if now_s != self._bucket_stamp:
            # 跨秒: 清掉中间跳过的秒(最多清 60 个)
            gap = min(60, now_s - self._bucket_stamp)
            for i in range(1, gap + 1):
                self._buckets[(self._bucket_stamp + i) % 60] = 0
            self._bucket_stamp = now_s
            self._bucket_idx = now_s % 60
        self._buckets[self._bucket_idx] += 1

    def used_last_minute(self) -> int:
        with self._lock:
            now_s = int(self._time())
            gap = now_s - self._bucket_stamp
            if gap >= 60:
                return 0
            if gap > 0:
                for i in range(1, gap + 1):
                    self._buckets[(self._bucket_stamp + i) % 60] = 0
                self._bucket_stamp = now_s
                self._bucket_idx = now_s % 60
            return sum(self._buckets)

    def acquire(self, timeout_s: float = 30.0) -> bool:
        """拿一个令牌。拿到返回 True; 超时返回 False(调用方按失败处理)。"""
        deadline = self._time() + max(0.0, timeout_s)
        while True:
            with self._lock:
                self._refill_locked()
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    self._record_use_locked()
                    return True
                need = (1.0 - self._tokens) / self._rate
            if self._time() + need > deadline:
                return False
            self._sleep(min(need, 0.25))


class CircuitBreaker:
    '连续 N 次传输层失败 → open 冷却 → half-open 放一个探测'

    def __init__(self, *, threshold: int = _BREAKER_THRESHOLD,
                 cooldown: float = _BREAKER_COOLDOWN, time_fn=time.monotonic) -> None:
        self._threshold = threshold
        self._cooldown = cooldown
        self._time = time_fn
        self._lock = threading.Lock()
        self._fails = 0
        self._state = "closed"       # closed | open | half_open
        self._opened_at = 0.0
        self._probe_inflight = False

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def allow(self) -> bool:
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if self._time() - self._opened_at < self._cooldown:
                    return False
                self._state = "half_open"
                self._probe_inflight = True
                return True
            # half_open: 只放一个探测在飞
            if self._probe_inflight:
                return False
            self._probe_inflight = True
            return True

    def record_reachable(self) -> None:
        """上游活着(2xx 或 4xx): 清零并关闭熔断。"""
        with self._lock:
            self._fails = 0
            self._state = "closed"
            self._probe_inflight = False

    def record_failure(self) -> None:
        with self._lock:
            self._probe_inflight = False
            if self._state == "half_open":
                self._state = "open"
                self._opened_at = self._time()
                return
            self._fails += 1
            if self._fails >= self._threshold:
                self._state = "open"
                self._opened_at = self._time()


class HttpSource:
    '一个上游源 = 限速器 + 熔断器 + 计数器'

    def __init__(self, name: str, rpm: int, *, timeout: float = 20.0,
                 headers: dict[str, str] | None = None,
                 time_fn=time.monotonic, sleep_fn=time.sleep,
                 register: bool = True) -> None:
        self.name = name
        self.default_timeout = timeout
        self.default_headers = headers or {"User-Agent": "Mozilla/5.0"}
        self._limiter = RateLimiter(rpm, time_fn=time_fn, sleep_fn=sleep_fn)
        self._breaker = CircuitBreaker(time_fn=time_fn)
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._recent_failures: deque = deque(maxlen=40)   # 最近的真实传输失败(已去掉证书段), 排查用
        self._counts = {"requests": 0, "retries": 0, "errors": 0,
                        "rate_limited": 0, "short_circuited": 0, "http_4xx": 0}
        if register:
            _register(self)

    # -- 内部 --------------------------------------------------------------
    def _bump(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + n

    def _note_failure(self, url: str, e: BaseException) -> None:
        """记一次真实传输失败: 类型计数 + 最近失败(路径去掉最后一段 —— 必盈把证书放在路径末段, 绝不能进记录)。"""
        kind = failure_kind(e)
        parts = urllib.parse.urlsplit(url).path.split("/")
        safe = "/".join(parts[:-1]) if len(parts) > 4 else "/".join(parts[:3])
        self._bump(f"fail_{kind}")
        with self._lock:
            self._recent_failures.append({"ts": time.strftime("%H:%M:%S"), "kind": kind, "path": safe})

    def _fetch_bytes(self, url: str, timeout: float, headers: dict[str, str],
                     retries: int) -> bytes:
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            if not self._breaker.allow():
                self._bump("short_circuited")
                raise SourceOpenError(f"{self.name} 熔断中(连续失败), 本次不打网络")


            is_probe = self._breaker.state == "half_open"
            probe_resolved = not is_probe
            try:
                if not self._limiter.acquire(timeout_s=max(timeout, 5.0)):
                    self._bump("rate_limited")
                    raise RateLimitTimeout(
                        f"{self.name} 等限速令牌超时(配额 {self._limiter.rpm}/min)")
                self._bump("requests")
                req = urllib.request.Request(url, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        raw = resp.read()
                    self._breaker.record_reachable()
                    probe_resolved = True
                    return raw
                except urllib.error.HTTPError as e:
                    if 400 <= e.code < 500:
                        # 上游活着, 是我们请求不对: 不重试、不计熔断, 直接上抛
                        self._breaker.record_reachable()
                        probe_resolved = True
                        self._bump("http_4xx")
                        self._bump("errors")
                        raise SourceError(f"{self.name} HTTP {e.code}") from e
                    last_exc = e
                    self._note_failure(url, e)
                    self._breaker.record_failure()
                    probe_resolved = True
                except Exception as e:      # URLError / timeout / OSError
                    last_exc = e
                    self._note_failure(url, e)
                    self._breaker.record_failure()
                    probe_resolved = True
            finally:
                if is_probe and not probe_resolved:
                    # 限速超时(或其它与上游无关的中途退出): 名额已占用但
                    # 没有真正探测到上游, 按"诚实的探测失败"处理并释放名额
                    # ——既不能装作探测成功, 也不能让名额永远卡在 inflight。
                    self._breaker.record_failure()
            if attempt < retries:
                self._bump("retries")
                self._sleep(0.5 * (3 ** attempt))    # 0.5s, 1.5s
        self._bump("errors")
        raise SourceError(f"{self.name} 取数失败: {last_exc!r}") from last_exc

    # -- 出口 --------------------------------------------------------------
    def get_json(self, url: str, *, timeout: float | None = None, retries: int = 2,
                 headers: dict[str, str] | None = None) -> Any:
        raw = self._fetch_bytes(url, timeout or self.default_timeout,
                                headers or self.default_headers, retries)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            # 上游返回了非 JSON(常见: 网关 HTML 错误页)。算失败但不再重试 ——
            # 重试同一个坏响应没有意义, 计数如实。
            self._bump("errors")
            raise SourceError(f"{self.name} 响应非 JSON: {e!r}") from e

    def get_text(self, url: str, *, timeout: float | None = None, retries: int = 2,
                 headers: dict[str, str] | None = None, encoding: str = "utf-8") -> str:
        raw = self._fetch_bytes(url, timeout or self.default_timeout,
                                headers or self.default_headers, retries)
        return raw.decode(encoding, errors="replace")

    def stats(self) -> dict:
        with self._lock:
            counts = dict(self._counts)
        counts.update({
            "source": self.name,
            "rpm_limit": self._limiter.rpm,
            "rpm_used_1min": self._limiter.used_last_minute(),
            "breaker_state": self._breaker.state,
            "recent_failures": list(self._recent_failures),
        })
        return counts


# -- 源注册表(供状态接口如实外显; 不许写死 available:true) ------------------
_REGISTRY: dict[str, HttpSource] = {}
_REGISTRY_LOCK = threading.Lock()


def _register(src: HttpSource) -> None:
    with _REGISTRY_LOCK:
        _REGISTRY[src.name] = src


def get_source(name: str, rpm: int = 600, **kw) -> HttpSource:
    """取(或惰性建)一个具名源。

    **每源独立熔断**是有意的: 指数行情的腾讯/新浪/东财是互为兜底的多源,
    共用一个熔断器会让"腾讯挂了"把新浪也一起短路, 兜底反而失效。
    """
    with _REGISTRY_LOCK:
        src = _REGISTRY.get(name)
        if src is not None:
            return src
    return HttpSource(name, rpm, **kw)      # __init__ 内自注册(幂等: 同名覆盖)


def all_stats() -> dict[str, dict]:
    with _REGISTRY_LOCK:
        sources = list(_REGISTRY.values())
    return {s.name: s.stats() for s in sources}
