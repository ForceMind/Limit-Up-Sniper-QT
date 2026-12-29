'批量取数遇到熔断器 open: 等冷却再重试, 而不是把后续标的全记成失败'

from __future__ import annotations

import time

from app.data_providers.http_client import _BREAKER_COOLDOWN, SourceOpenError

PATIENCE_BUDGET_S = 120.0
GIVEUP_S = 300.0
state = {"giveup_until": 0.0, "sleep": time.sleep, "clock": time.monotonic}


def patient_call(call):
    """执行 call(); 抛 SourceOpenError 时等一个冷却再试。只对熔断短路等待, 其他异常原样抛出。"""
    clock, sleep = state["clock"], state["sleep"]
    start = clock()
    while True:
        try:
            return call()
        except SourceOpenError:
            now = clock()
            if now < state["giveup_until"] or now - start >= PATIENCE_BUDGET_S:
                state["giveup_until"] = max(state["giveup_until"], now + GIVEUP_S)
                raise
            sleep(_BREAKER_COOLDOWN + 1.0)


def reset_giveup() -> None:
    """清掉放弃窗口。失败标的的重试轮次开始前必须调用: 否则"等一会儿再重试"落在放弃窗口内, 重试全部瞬间失败。"""
    state["giveup_until"] = 0.0
