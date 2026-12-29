'旧上游 SDK 客户端兼容桩'
from __future__ import annotations


def get_client():
    raise RuntimeError("旧上游 SDK 已移除, 当前数据源为必盈(data_provider=biying)")


def get_async_client():
    raise RuntimeError("旧上游 SDK 已移除, 当前数据源为必盈(data_provider=biying)")


def get_paid_realtime_client():
    return None


def reset_clients() -> None:
    return None


def current_mode() -> str:
    """历史档位概念: none=无旧SDK key。Biying 模式下恒为 none。"""
    return "none"


def current_endpoint() -> str:
    return ""


def legacy_quote_channel_available() -> bool:
    '旧上游 SDK 的"一次请求覆写今日日K"通道是否还能用'
    try:
        get_client()
    except Exception:
        return False
    return True
