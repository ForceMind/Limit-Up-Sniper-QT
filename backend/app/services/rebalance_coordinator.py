"""模拟调仓协调器。

统一取价、确定仓位上限、向模拟账本提交目标组合并汇总结果。
锁、模拟成交、记账与跟随投递由 ModelRuntime 管理。
"""
from __future__ import annotations

import logging
import math

logger = logging.getLogger(__name__)


def fetch_prices(data_dir, models, target_codes) -> tuple[dict[str, float], set[str], dict[str, float]]:
    '目标+各模型持仓一次性取实时价(单一真源)'
    prices: dict[str, float] = {}
    untradable: set[str] = set()
    prev_closes: dict[str, float] = {}
    try:
        from app.services.index_sources import stock_realtime, untradable_codes
        from app.services.paper_account import PaperAccount
        codes = {str(c).strip() for c in target_codes if str(c).strip()}
        for m in models:
            try:
                acc = PaperAccount(data_dir, initial_cash=m.initial_capital,
                                   account_id=f"model_{m.id}")
                codes |= set(acc.state.get("positions", {}).keys())
            except Exception as e:
                logger.warning("读取模型持仓失败(不阻断取价) %s: %s", m.id, e)
        if not codes:
            return {}, set(), {}
        rt, _src = stock_realtime(sorted(codes))
        untradable, _unknown = untradable_codes(rt)
        if untradable:
            logger.warning("调仓取价: %d 只此刻不可交易(停牌/盘口无挂单), 本轮不买不卖: %s",
                           len(untradable), sorted(untradable))
        for c, q in rt.items():
            if c in untradable:
                continue
            if q.get("last_price"):
                prices[c] = float(q["last_price"])
            if q.get("prev_close"):
                prev_closes[c] = float(q["prev_close"])
    except Exception as e:
        logger.warning("调仓取价失败: %s", e)
    return prices, untradable, prev_closes


def decide_exposure(repo, data_dir) -> tuple[float, dict]:
    """确定调仓的全局仓位上限，公开模式使用各模型自带的仓位配置。"""
    from app.services.nn_resolver import private_models_enabled

    if not private_models_enabled():
        # 1.0 表示没有额外的全局限制。模拟调仓仍按各模型配置限制实际仓位。
        return 1.0, {"source": "model_config", "note": "模拟调仓按各模型的仓位上限执行"}
    from app.services.bar_nn_server import market_exposure

    exposure, details = market_exposure(repo, data_dir)
    if not math.isfinite(exposure) or not 0 <= exposure <= 1:
        raise ValueError("仓位上限必须在 [0, 1] 范围内")
    return exposure, details


def execute(data_dir, model, targets, prices, as_of, exposure, untradable=None,
            depth_service=None, prev_closes=None, *, allow_history: bool = False) -> dict:
    '单模型调仓执行(转发到 ModelRuntime + ExternalRebalanceRoute; 锁/幂等/投递归它)'
    from app.services.bar_nn_live import rebalance_to_targets
    return rebalance_to_targets(data_dir, model, targets, prices, as_of, exposure=exposure,
                                untradable=untradable, depth_service=depth_service,
                                prev_closes=prev_closes, allow_history=allow_history)


def run_batch(repo, data_dir, models, targets_by_model: dict, as_of: str,
             depth_service=None) -> dict:
    '批量模拟调仓，统一取价后逐模型执行'
    from app.services.limit_rules import bare_code

    codes_by_model = {mid: [bare_code(str(code).strip()) for code in codes]
                      for mid, codes in targets_by_model.items()}
    all_codes = {code for codes in codes_by_model.values() for code in codes}
    prices, untradable, prev_closes = fetch_prices(data_dir, models, all_codes)
    exposure, trend = decide_exposure(repo, data_dir)
    results, pending = {}, 0
    for m in models:
        tg = [{"code": code} for code in codes_by_model.get(m.id, [])]
        r = execute(data_dir, m, tg, prices, as_of, exposure, untradable=untradable,
                   depth_service=depth_service, prev_closes=prev_closes)
        results[m.id] = r


        pending += int((r.get("skips") or {}).get("无价", 0))
    return {"exposure": exposure, "trend": trend, "results": results,
            "pending_prices": pending, "prices_n": len(prices),

            "untradable": sorted(untradable)}
