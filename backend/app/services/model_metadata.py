'模型**非交易**元数据维护: 回测净值曲线 + 展示文字'
from __future__ import annotations

import logging
import math
from datetime import date

from app.services.quant_models import (
    ModelStore,
    returns_from_curve,
    sharpe_maxdd_from_curve,
)

logger = logging.getLogger(__name__)

MIN_CURVE_POINTS = 30


ALLOWED_DISPLAY_FIELDS = frozenset({"note", "form", "scoring"})
_PARAM_DISPLAY_FIELDS = frozenset({"form", "scoring"})
# 调用方若试图直接指定指标, 明确报错而不是忽略 —— 见模块 docstring。
DERIVED_ONLY_KEYS = frozenset({
    "sharpe", "max_drawdown", "total_return", "annual_return", "metrics", "window",
})


class MetadataUpdateError(ValueError):
    """入参非法(调用方转成 400)。"""


def _clean_curve(curve) -> list[dict]:
    '校验并归一曲线: [{date: YYYY-MM-DD, equity: float>0}], 按日期去重取最后、升序'
    if not isinstance(curve, list):
        raise MetadataUpdateError("curve 必须是数组")
    by_date: dict[str, float] = {}
    for i, p in enumerate(curve):
        if not isinstance(p, dict):
            raise MetadataUpdateError(f"curve[{i}] 不是对象")
        d = str(p.get("date", ""))[:10]
        v = p.get("equity", p.get("value"))
        try:
            date.fromisoformat(d)
        except ValueError:
            raise MetadataUpdateError(f"curve[{i}].date 非法: {d!r}(需 YYYY-MM-DD)") from None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            raise MetadataUpdateError(f"curve[{i}].equity 非数字: {v!r}") from None


        if not math.isfinite(fv):
            raise MetadataUpdateError(
                f"curve[{i}].equity 必须是有限数, 得到 {fv}"
                "(inf/nan 会静默推出 -100% 回撤这类假指标)")
        if not fv > 0:
            raise MetadataUpdateError(f"curve[{i}].equity 必须 >0, 得到 {fv}")
        by_date[d] = fv
    if len(by_date) < MIN_CURVE_POINTS:
        raise MetadataUpdateError(
            f"曲线仅 {len(by_date)} 个交易日, 少于 {MIN_CURVE_POINTS} 天不足以推导年化/回撤")
    return [{"date": d, "equity": by_date[d]} for d in sorted(by_date)]


def _usable_curve_points(curve) -> int:
    '按 `sharpe_maxdd_from_curve` 的**同一口径**数有效点(同日去重、值须可转 float)'
    dates = set()
    for p in curve or []:
        if not isinstance(p, dict):
            continue
        d = str(p.get("date", ""))[:10]
        v = p.get("equity", p.get("value"))
        if not d or v in (None, ""):
            continue
        try:
            float(v)
        except (TypeError, ValueError):
            continue
        dates.add(d)
    return len(dates)


# 与 sharpe_maxdd_from_curve 的 `if len(daily) < 3: return 0.0, 0.0` 对齐。
_MIN_SHARPE_POINTS = 3


def apply_backtest_curve(store: ModelStore, model_id: str, curve,
                         note: str | None = None) -> dict:
    '写入回测净值曲线, **并由曲线重算**指标与窗口'
    model = store.get(model_id)
    if model is None:
        raise LookupError(f"模型不存在: {model_id}")

    clean = _clean_curve(curve)
    before = {"points": len(model.backtest_curve or []),
              "sharpe": model.metrics.sharpe,
              "max_drawdown": model.metrics.max_drawdown,
              "total_return": model.metrics.total_return,
              "annual_return": model.metrics.annual_return,
              "window": dict(model.window or {})}

    sharpe, mdd = sharpe_maxdd_from_curve(clean)
    total, annual = returns_from_curve(clean)
    model.backtest_curve = clean
    model.metrics.sharpe = sharpe
    model.metrics.max_drawdown = mdd
    model.metrics.total_return = total
    model.metrics.annual_return = annual
    model.window = {"start": clean[0]["date"], "end": clean[-1]["date"]}
    if note is not None:
        model.note = str(note)
    store.save(model)

    after = {"points": len(clean), "sharpe": sharpe, "max_drawdown": mdd,
             "total_return": total, "annual_return": annual, "window": model.window}
    # 展示指标变更必须留痕: 事后要能回答"页面上那个年化是哪天写进去的、由哪条曲线推的"
    logger.info("模型回测曲线已更新: %s(%s) %s → %s", model.name, model_id, before, after)
    return {"name": model.name, "before": before, "after": after}


def recompute_intraday_sharpe(store: ModelStore, *, dry_run: bool = True) -> dict:
    '用修正后的年化因子重算**盘中模型的夏普**(仅夏普)'
    from app.services.quant_models import is_intraday_model, sharpe_maxdd_from_curve

    changed, skipped, n_zero = [], 0, 0
    for m in store.list():
        if not is_intraday_model(m):
            continue
        curve = getattr(m, "backtest_curve", None)


        if _usable_curve_points(curve) < _MIN_SHARPE_POINTS:
            skipped += 1
            continue
        sharpe, _mdd_ignored = sharpe_maxdd_from_curve(curve)
        if not sharpe:
            n_zero += 1        # 正常写入, 只是单独计数便于人工复核这批"真 0"
        if m.metrics.sharpe == sharpe:
            continue
        changed.append({"id": m.id, "name": m.name, "listed": m.listed,
                        "before": {"sharpe": m.metrics.sharpe},
                        "after": {"sharpe": sharpe},
                        "max_drawdown_kept": m.metrics.max_drawdown})
        if not dry_run:
            m.metrics.sharpe = sharpe
            store.save(m)
    if not dry_run and changed:
        logger.info("盘中模型夏普按真实点频重算: %d 个已更新(回撤未动)", len(changed))
    return {"dry_run": dry_run, "n_changed": len(changed),
            "n_skipped_no_curve": skipped, "n_sharpe_zero": n_zero,
            "changed": changed}


def update_display_text(store: ModelStore, model_id: str, patch: dict) -> dict:
    '改展示文字(note / genome.params.form)'
    model = store.get(model_id)
    if model is None:
        raise LookupError(f"模型不存在: {model_id}")
    if not isinstance(patch, dict) or not patch:
        raise MetadataUpdateError("未指定要修改的字段")
    stolen = set(patch) & DERIVED_ONLY_KEYS
    if stolen:
        raise MetadataUpdateError(
            f"{sorted(stolen)} 由回测曲线推导, 不接受直接指定 —— 请改用 set_backtest_curve")
    bad = set(patch) - ALLOWED_DISPLAY_FIELDS
    if bad:
        raise MetadataUpdateError(
            f"不允许修改的字段: {sorted(bad)}(白名单: {sorted(ALLOWED_DISPLAY_FIELDS)}); "
            "交易参数请走 set_model_params")

    before, after = {}, {}
    if "note" in patch:
        before["note"], model.note = model.note, str(patch["note"])
        after["note"] = model.note
    touched = _PARAM_DISPLAY_FIELDS & set(patch)
    if touched:
        params = dict(model.genome.params or {})
        for k in sorted(touched):
            before[k] = params.get(k)
            params[k] = str(patch[k])
            after[k] = params[k]
        model.genome.params = params
    store.save(model)
    logger.info("模型展示文字已更新: %s(%s) %s → %s", model.name, model_id, before, after)
    return {"name": model.name, "before": before, "after": after}
