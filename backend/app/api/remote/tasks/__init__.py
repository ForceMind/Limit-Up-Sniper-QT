from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class Ctx:
    """handler 的执行上下文 —— 原分支体在闭包里拿到的东西, 原样传进来。

    q(name, default): 参数读取(query 优先, body 兜底), 即原 `_q`。
    """

    request: Any
    body: dict
    task: str
    store: Any          # quant_models.ModelStore
    dd: Any             # data_dir(Path)
    eng: Any            # strategy_engine
    q: Callable[[str, Any], Any]


_DISPATCH: dict[str, Callable[[Ctx], dict]] = {}


def register(name: str):
    '登记一个任务 handler'
    def deco(fn: Callable[[Ctx], dict]):
        if name in _DISPATCH:
            raise RuntimeError(f"任务 {name} 被重复注册: {fn.__module__}")
        _DISPATCH[name] = fn
        return fn
    return deco


def dispatch(task: str) -> Callable[[Ctx], dict] | None:
    return _DISPATCH.get(task)


def migrated() -> list[str]:
    """已搬进本包的任务名(供棘轮核对"搬走的必须从 if 链里消失")。"""
    return sorted(_DISPATCH)


# 批次模块在此导入(导入即注册)。新批次搬完加一行。
from app.api.remote.tasks import data as _data  # noqa: F401
from app.api.remote.tasks import data_health as _data_health  # noqa: F401
from app.api.remote.tasks import diag as _diag  # noqa: F401
from app.api.remote.tasks import models_ as _models  # noqa: F401
from app.api.remote.tasks import news as _news  # noqa: F401
from app.api.remote.tasks import nn as _nn  # noqa: F401
from app.api.remote.tasks import ops as _ops  # noqa: F401
from app.api.remote.tasks import run_ as _run  # noqa: F401
