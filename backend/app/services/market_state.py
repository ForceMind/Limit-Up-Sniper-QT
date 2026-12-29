"""市场宽度与可选模型状态。"""
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

_TTL = 600.0
_lock = threading.Lock()
_cache: dict = {"ts": 0.0, "data": None}

_REGIME_LABEL = {"weak": "弱市·暂停开仓", "neutral": "中性·正常开仓",
                 "strong": "强市·正常开仓"}
_REGIME_RULE = "近五日中位涨跌与市场涨跌家数比的方向一致性"
_NN_RULE = "由已配置的模型提供"


def _compute(repo, data_dir) -> dict:
    out: dict = {}
    try:
        from app.services.market_breadth import market_regime
        reg = market_regime(repo)
        r = reg.get("regime", "unknown")
        ready = r in ("weak", "neutral", "strong")
        out["intraday_gate"] = {
            **reg,
            "data_status": "ready" if ready else "insufficient",
            "label": _REGIME_LABEL.get(r, "数据不足·状态未知"),
            "open_allowed": (r != "weak") if ready else None,
            "rule": _REGIME_RULE,
        }
    except Exception as e:
        logger.warning("regime 计算失败: %s", e)
        out["intraday_gate"] = {"regime": "unknown", "data_status": "error",
                                "label": "数据异常", "open_allowed": None,
                                "error": str(e)[:80]}
    from app.services.nn_resolver import private_models_enabled
    if not private_models_enabled():
        out["nn_gate"] = {"data_status": "unavailable", "exposure": None,
                          "label": "未配置模型适配器", "rule": _NN_RULE}
        return out
    try:
        from app.services.bar_nn_server import market_exposure
        exposure, trend = market_exposure(repo, data_dir)
        nn_ready = "above" in trend
        out["nn_gate"] = {
            "exposure": exposure, **trend,
            "data_status": "ready" if nn_ready else "insufficient",
            "label": ("满仓" if exposure >= 1.0 else f"降仓至{exposure:.0%}")
                     + ("" if nn_ready else "(数据不足, 兜底值)"),
            "rule": _NN_RULE,
        }
    except Exception as e:
        logger.warning("exposure 计算失败: %s", e)
        out["nn_gate"] = {"data_status": "error", "label": "数据异常", "error": str(e)[:80]}
    return out


def get_state(repo, data_dir, *, force: bool = False) -> dict:
    """总闸状态(10分钟缓存)。force=True 强制重算(调度器盘后预热用)。"""
    now = time.time()
    with _lock:
        if not force and _cache["data"] is not None and now - _cache["ts"] < _TTL:
            return _cache["data"]
    data = _compute(repo, data_dir)
    with _lock:
        _cache["data"] = data
        _cache["ts"] = time.time()
    return data


def regime(repo) -> str:
    """盘中信号闸的 regime 原值(复用同一缓存避免各处重算), 算不出返回 "unknown"。

    交易路径不直接用它判放行: 走 `gate_regime`/`open_gate`(算不出时沿用当日成功判定, 没有就暂停开新仓)。
    """
    try:
        st = get_state(repo, None)
        return str(st.get("intraday_gate", {}).get("regime") or "unknown")
    except Exception:
        return "unknown"


# 交易路径用: 当日最后一次成功判定(进程内, 持 _lock 读写)。重启即丢 —— 重启后首个周期若算不出,
# 就按 unavailable 暂停开新仓(fail-closed), 这是预期行为。
_KNOWN = ("weak", "neutral", "strong")
_last_good: dict = {"regime": None, "day": None}
_alarmed: dict = {"day": None}
UNAVAILABLE_REASON = "弱市闸算不出且今日无可信判定, 已暂停开新仓"


def gate_regime(repo) -> tuple[str, str]:
    '交易路径的 regime + 来源标记: live(本次算出) / last_good(算不出, 沿用今天最后一次成功判定) /'
    from app.services.trade_calendar import cn_now

    try:
        r = regime(repo)
    except Exception as e:   # 异常与 unknown 同等对待: 先看今天有没有可信判定, 绝不按中性放行
        logger.warning("regime 取值异常, 按算不出处理: %s", e)
        r = "unknown"
    day = cn_now().date()
    with _lock:
        if r in _KNOWN:
            _last_good.update(regime=r, day=day)
            return r, "live"
        if _last_good["day"] == day and _last_good["regime"] in _KNOWN:
            return _last_good["regime"], "last_good"
    return "unknown", "unavailable"


def open_gate(app_state, data_dir) -> tuple[bool, dict]:
    '盘中开新仓前的弱市闸'
    try:
        reg, src = gate_regime(getattr(app_state, "repo", None))
    except Exception as e:
        logger.warning("弱市闸取值异常, 按算不出处理: %s", e)
        reg, src = "unknown", "unavailable"
    if src == "unavailable":
        from app.services.trade_calendar import cn_now

        day = cn_now().date()
        logger.warning("弱市闸: %s", UNAVAILABLE_REASON)
        with _lock:
            first = _alarmed["day"] != day
            _alarmed["day"] = day
        if first:   # 每 tick 都会走到这里; 告警每天只发一次, 免得刷屏运维状态
            from app.services import ops_notify
            ops_notify.alarm("regime", "弱市闸算不出, 已暂停开新仓", UNAVAILABLE_REASON, data_dir=data_dir)
        return True, {"regime": "unknown", "regime_source": src, "reason": UNAVAILABLE_REASON}
    fields = {} if src == "live" else {"regime": reg, "regime_source": src}
    if src == "last_good":
        logger.warning("弱市闸本次算不出, 沿用今日最后一次成功判定 regime=%s", reg)
    if reg == "weak":
        logger.info("弱市(regime=weak), 盘中信号暂停开仓")
        return True, {"regime": "weak", **fields}
    return False, fields


def invalidate() -> None:
    with _lock:
        _cache["data"] = None
        _cache["ts"] = 0.0
