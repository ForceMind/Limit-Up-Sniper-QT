from __future__ import annotations

import logging
import threading
from datetime import datetime

logger = logging.getLogger(__name__)

#: 交易依赖的调用(可以用满额度)。判据落在 purpose 上 —— 与审计里记的同一个字段。
#: 这里**列举高优先级**而不是列举低优先级: 新增用途默认落进"可延迟",
#: 想要高优先级必须来这里显式登记(默认强制, 不是默认放行)。
CRITICAL_PURPOSES = frozenset({
    "intraday_signal",
    "market_regime",
    "diagnose",
    "review",
})

def is_critical(purpose: str) -> bool:
    'purpose 是否属于交易依赖(可用满额度)'
    key = (purpose or "").split(":", 1)[0].strip()
    return key in CRITICAL_PURPOSES or (purpose or "").strip() in CRITICAL_PURPOSES


_lock = threading.Lock()
_cache: dict = {"day": "", "cost": 0.0, "calls": 0, "ts": 0.0}


def _parse_ts(ts) -> datetime | None:
    """审计 ts(ISO, 北京时间)→ datetime; 解析不了返回 None(按空闲档处理)。"""
    try:
        return datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None


def _today_cn() -> str:
    from app.services.trade_calendar import cn_now
    return cn_now().strftime("%Y-%m-%d")


def today_usage(data_dir, *, force: bool = False) -> dict:
    """当日累计花费与次数(真源=审计账本)。5 秒内复用缓存, 防高频调用把账本读爆。"""
    import time as _t

    from app.services import ai_audit, ai_peak
    day = _today_cn()
    now = _t.time()
    with _lock:
        if (not force and _cache["day"] == day and now - _cache["ts"] < 5.0):
            # 变量名绝不复用 _t(那是上面 import time as _t) —— P4-1 同款遮蔽陷阱,
            # 这次在复查里抓到: 现在恰好无害, 但后面谁加一行 _t.time() 就炸。
            _tok = _cache.get("tok") or (0, 0, 0, 0)
            return {"day": day, "cost_cny": _cache["cost"], "calls": _cache["calls"],
                    "prompt_tokens": _tok[0], "completion_tokens": _tok[1],
                    "cache_hit_tokens": _tok[2], "calls_without_usage": _tok[3],
                    "read_error": _cache.get("err", "")}
    cost = 0.0
    calls = 0
    read_error = ""
    _prices: dict = {}          # (model, tier) → 单价, 每天几百条记录只查几次表
    tok_in = tok_out = tok_hit = 0
    no_usage = 0
    try:
        page = ai_audit.read(data_dir, limit=100000, offset=0, month=day[:7])


        if page.get("read_errors"):
            raise OSError("; ".join(page["read_errors"]))
        for r in page.get("items", []):
            if str(r.get("ts", ""))[:10] != day:
                continue
            calls += 1


            _m = str(r.get("model", "") or "")
            _tier = str(r.get("price_tier", "") or "") or ai_peak.tier(_parse_ts(r.get("ts")))
            _key = (_m, _tier)
            if _key not in _prices:
                _prices[_key] = ai_audit.price_for_tier(data_dir, _m, _tier)
            _pr = _prices[_key]
            _hit = int(r.get("cache_hit_tokens", 0) or 0)
            _miss = max(0, int(r.get("prompt_tokens", 0) or 0) - _hit)
            cost += (_miss / 1e6 * _pr["in"] + _hit / 1e6 * _pr["cache_in"]
                     + int(r.get("completion_tokens", 0) or 0) / 1e6 * _pr["out"])
            tok_in += int(r.get("prompt_tokens", 0) or 0)
            tok_out += int(r.get("completion_tokens", 0) or 0)
            tok_hit += int(r.get("cache_hit_tokens", 0) or 0)
            # 拿不到 usage 的调用(流式网关不回传): 账本记 0, 但**必须报出条数** ——
            # 否则"账本花费"与供应商账单对不上时, 看不出差额从哪来。
            if "usage缺失" in str(r.get("function", "")):
                no_usage += 1
    except Exception as e:


        logger.error("AI 预算: 读审计账本失败, 闸门转为保守模式(拦可延迟任务): %s", e)
        read_error = str(e)[:200]
    with _lock:
        _cache.update(day=day, cost=cost, calls=calls, ts=now, err=read_error,
                      tok=(tok_in, tok_out, tok_hit, no_usage))
    return {"day": day, "cost_cny": round(cost, 4), "calls": calls,
            "prompt_tokens": tok_in, "completion_tokens": tok_out,
            "cache_hit_tokens": tok_hit, "calls_without_usage": no_usage,
            "read_error": read_error}


def invalidate() -> None:
    """写入新审计后让缓存失效(record 之后调, 使连续调用能及时看到累加)。"""
    with _lock:
        _cache["ts"] = 0.0


def limits() -> dict:
    '当前生效的额度(**偏好优先, 环境变量兜底**)'
    from app.services.preferences import get_ai_cost_settings
    v = get_ai_cost_settings()["values"]
    return {
        "budget_cny": float(v.get("ai_daily_budget_cny") or 0),
        "max_calls": int(v.get("ai_daily_max_calls") or 0),
        "deferrable_ratio": float(v.get("ai_deferrable_ratio") or 0),
    }


def check(data_dir, *, purpose: str = "", function: str = "") -> tuple[bool, str]:
    """闸门判定: 返回 (是否放行, 中文拒绝原因)。放行时原因为空串。

    额度为 0/负 = 该轴不设限(便于本地开发关掉), 但**不是默认值** —— 默认是有限额的。
    """
    lim = limits()
    if lim["budget_cny"] <= 0 and lim["max_calls"] <= 0:
        return True, ""
    use = today_usage(data_dir)
    critical = is_critical(purpose)
    if use.get("read_error"):


        if not critical:
            return False, (f"AI 预算账本读取失败({use['read_error']}), "
                           f"可延迟任务保守拒绝; 交易依赖不受影响。")
        logger.error("AI 预算账本不可读, 放行交易依赖调用(purpose=%s)", purpose)
        return True, ""
    # 可延迟的活只能用到 ratio 那条线, 剩下的留给交易依赖
    ratio = 1.0 if critical else max(0.0, min(1.0, lim["deferrable_ratio"]))
    if lim["budget_cny"] > 0:
        cap = lim["budget_cny"] * ratio
        if use["cost_cny"] >= cap:
            return False, (
                f"AI 当日花费已达上限({use['cost_cny']:.2f}/{cap:.2f} 元"
                f"{'' if critical else ', 可延迟任务额度'}), 本次调用被拒。"
                f"用途={purpose or '未标注'}; 调高上限改 AI_DAILY_BUDGET_CNY。")
    if lim["max_calls"] > 0:
        cap_n = int(lim["max_calls"] * ratio)
        if use["calls"] >= cap_n:
            return False, (
                f"AI 当日调用次数已达上限({use['calls']}/{cap_n} 次"
                f"{'' if critical else ', 可延迟任务额度'}), 本次调用被拒。"
                f"用途={purpose or '未标注'}; 调高上限改 AI_DAILY_MAX_CALLS。")
    return True, ""


def status(data_dir) -> dict:
    """给状态接口/告警用的完整视图(**只说实话**: 用量、上限、两轴余量、是否已触发)。"""
    lim = limits()
    use = today_usage(data_dir, force=True)
    out = {**use, **lim}
    out["cost_pct"] = (round(use["cost_cny"] / lim["budget_cny"] * 100, 1)
                       if lim["budget_cny"] > 0 else None)
    out["calls_pct"] = (round(use["calls"] / lim["max_calls"] * 100, 1)
                        if lim["max_calls"] > 0 else None)
    out["deferrable_blocked"] = not check(data_dir, purpose="news_analysis")[0]
    out["critical_blocked"] = not check(data_dir, purpose="intraday_signal")[0]
    # 峰谷状态如实报: 关掉时只说"未启用", 不再回显窗口(否则看着像还在按峰谷计费)
    from app.services import ai_peak
    out["peak_pricing"] = ai_peak.enabled()
    out["peak_windows"] = ai_peak.current_spec() if ai_peak.enabled() else ""
    out["price_tier_now"] = ai_peak.tier()
    return out


class BudgetExceeded(RuntimeError):
    """超限拒绝。**独立异常类型**: 调用方要能把它与网络错误区分开(前者不该重试)。"""
