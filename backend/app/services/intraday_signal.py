"""交易时钟、用户目录的盘中信号记录及可选信号提供方。"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading
from datetime import date, datetime
from pathlib import Path

from app.services.nn_resolver import PrivateModelUnavailable, private_model_callable
from app.services.trade_calendar import cn_now, is_trading_time

logger = logging.getLogger(__name__)
_POLL_LOCK = threading.Lock()

_REASON_CN = {
    "off_hours": "非盘中时段",
    "board_permission": "板块权限不允许",
    "no_data": "行情数据缺失",
    "no_bar": "入场K线未走完",
    "no_prev_close": "缺少前一交易日收盘价",
    "factor_filter": "策略筛选条件未通过",
    "limit_board": "已涨停不可买入",
    "limit_sealed": "涨停价上无卖单",
    "limit_depth_unknown": "涨停盘口数据缺失",
    "bad_price": "价格异常",
    "gbdt_below_threshold": "模型打分低于阈值",
}


def _reason_cn(raw: str) -> str:
    if not raw:
        return raw
    translation = _REASON_CN.get(raw)
    if translation is None:
        logger.warning("未知的决策原因码 %s", raw)
        return raw
    return translation


def _log_dec(
    data_dir, model, code, signal, result, cfg, is_gbdt, decision,
    price=None, qty=None, reason_override=None,
):
    """记录一次模型决策，成交模块可提供实际拒绝原因。"""
    from app.services.decision_log import log_decision

    record = {
        "model_id": model.id,
        "model_name": model.name,
        "model_kind": "gbdt" if is_gbdt else "intraday",
        "code": code,
        "sig_ts": signal.get("ts", ""),
        "sig_title": str(signal.get("title", ""))[:60],
        "sig_category": signal.get("category", ""),
        "decision": decision,
        "reason": reason_override if reason_override is not None else _reason_cn(result.get("reason", "")),
    }
    for key in ("score", "features", "threshold", "thresholds"):
        if key in result:
            record[key] = result[key]
    if price is not None:
        record["price"] = price
    if qty is not None:
        record["qty"] = qty
    return log_decision(data_dir, record)


def _limit_up_gate(code: str, decision: dict, depth_service) -> dict:
    """检查可选盘口数据是否显示涨停价上还有卖单。"""
    from app.services.limit_rules import LIMIT_UP_POLICY, bare_code

    if LIMIT_UP_POLICY != "queue":
        return {**decision, "ok": False, "reason": "limit_board"}
    if depth_service is None:
        return {**decision, "ok": False, "reason": "limit_depth_unknown"}

    entry = None
    try:
        sealed_map = depth_service.get_sealed_map(cn_now().date(), is_down=False)
        entry = sealed_map.get(code) or sealed_map.get(bare_code(code))
    except Exception as exc:
        logger.warning("涨停盘口缓存读取失败 %s: %s", code, exc)
    if entry and entry.get("ready") and isinstance(entry.get("sealed"), bool):
        if entry["sealed"]:
            return {**decision, "ok": False, "reason": "limit_sealed"}
        return {**decision, "ok": True, "reason": "", "limit_up_with_ask": True,
                "depth_source": "batch_cache", "limit_bid_vol": entry.get("vol")}

    try:
        probe = depth_service.probe_limit_up_buyable(code)
    except Exception as exc:
        logger.warning("涨停盘口查询失败 %s: %s", code, exc)
        probe = None
    if not probe or not isinstance(probe.get("sealed"), bool):
        return {**decision, "ok": False, "reason": "limit_depth_unknown"}
    if probe["sealed"]:
        return {**decision, "ok": False, "reason": "limit_sealed"}
    return {**decision, "ok": True, "reason": "", "limit_up_with_ask": True,
            "depth_source": "on_demand", "ask1_vol": probe.get("ask1_vol")}


def in_trading_window(now: datetime | None = None) -> bool:
    """是否处于交易所连续交易时段。"""
    return is_trading_time(now)


def read_signals(data_dir, limit: int = 50, today_only: bool = True) -> list[dict]:
    """读取用户目录中的信号记录，最新记录优先。"""
    path = Path(data_dir) / "intraday_signals.jsonl"
    if limit <= 0 or not path.is_file():
        return []
    today = date.today().isoformat()
    signals = []
    for line in reversed(path.read_text(encoding="utf-8").splitlines()):
        try:
            signal = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(signal, dict):
            continue
        if today_only and not str(signal.get("ts", "")).startswith(today):
            continue
        signals.append(signal)
        if len(signals) == limit:
            break
    return signals


async def poll_once(app_state, data_dir) -> dict:
    """调用显式配置的盘中信号提供方。"""
    if not _POLL_LOCK.acquire(blocking=False):
        return {"status": "busy"}
    try:
        return await _poll_impl(app_state, data_dir)
    except PrivateModelUnavailable:
        return {"status": "unavailable", "reason": "盘中信号需要配置私有策略插件。"}
    finally:
        _POLL_LOCK.release()


async def _call_provider(operation, app_state, data_dir):
    if inspect.iscoroutinefunction(operation):
        return await operation(app_state, data_dir)
    task = asyncio.create_task(asyncio.to_thread(operation, app_state, data_dir))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # 线程中的组件仍可能写入数据，等待它结束后再释放轮询锁。
        try:
            await task
        finally:
            raise


async def _poll_impl(app_state, data_dir) -> dict:
    from app.services.market_state import open_gate

    poll = await asyncio.to_thread(private_model_callable, "intraday_signal", "poll_once")
    try:
        close_positions = await asyncio.to_thread(
            private_model_callable, "intraday_signal", "close_positions",
        )
    except PrivateModelUnavailable:
        close_positions = None
    if close_positions is not None:
        try:
            await _call_provider(close_positions, app_state, data_dir)
        except Exception as exc:
            logger.warning("盘中退出处理失败: %s", exc)

    blocked, gate_fields = await asyncio.to_thread(open_gate, app_state, data_dir)
    if blocked:
        return {"status": "ok", "new_news": 0, "analyzed": 0, "signals": 0, **gate_fields}
    result = await _call_provider(poll, app_state, data_dir)
    return {**result, **gate_fields}
