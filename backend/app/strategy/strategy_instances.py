'AI 命名策略实例(G1)'
from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from app.strategy.engine import StrategyDef

logger = logging.getLogger(__name__)

ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")


# ── 存储 ────────────────────────────────────────────────────────────
def _dir(data_dir: Path) -> Path:
    d = data_dir / "strategies" / "instances"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(data_dir: Path, instance_id: str) -> Path:
    return _dir(data_dir) / f"{instance_id}.json"


def save_instance(data_dir: Path, instance: dict[str, Any]) -> None:
    """原子写实例定义(全量覆盖)。instance 至少含 id/name/base_id/overrides。"""
    iid = instance["id"]
    if not ID_RE.match(iid):
        raise ValueError("实例 id 只允许小写字母/数字/下划线, ≤40 位")
    p = _path(data_dir, iid)

    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(instance, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_instance(data_dir: Path, instance_id: str) -> dict[str, Any] | None:
    p = _path(data_dir, instance_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("load instance %s failed: %s", instance_id, e)
        return None


def list_instances(data_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(_dir(data_dir).glob("*.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception as e:
            logger.warning("list instance %s failed: %s", f.name, e)
    return out


def delete_instance(data_dir: Path, instance_id: str) -> bool:
    p = _path(data_dir, instance_id)
    if p.exists():
        p.unlink()
        return True
    return False


# ── 从 base + overrides 烘焙成 StrategyDef(复用 base 代码)────────────
def _bake_params(fn, baked: dict[str, Any]):
    '把实例选定的参数值烘焙进策略函数: 调用时无需外部再传 params 即用实例值'
    if fn is None or not baked:
        return fn

    def wrapped(df, params=None, *rest):
        merged = {**baked, **(params or {})}
        return fn(df, merged, *rest)

    return wrapped


def build_instance_def(base: StrategyDef, instance: dict[str, Any]) -> StrategyDef:
    """基于基座 StrategyDef + 实例 overrides 构建一个新命名 StrategyDef(不产生新代码)。"""
    ov = instance.get("overrides") or {}
    meta = copy.deepcopy(base.meta)
    meta.pop("public_example", None)
    meta["id"] = instance["id"]
    meta["name"] = instance.get("name") or instance["id"]
    meta["description"] = instance.get("description", "")
    meta["base_id"] = base.meta.get("id")

    # scoring: base ∪ 实例(实例优先)
    base_scoring = base.meta.get("scoring", {}) or {}
    meta["scoring"] = {**base_scoring, **(ov.get("scoring") or {})}
    if ov.get("order_by"):
        meta["order_by"] = ov["order_by"]
    if ov.get("limit") is not None:
        meta["limit"] = int(ov["limit"])

    # basic_filter: base ∪ 实例(实例优先)
    basic_filter = {**(base.basic_filter or {}), **(ov.get("basic_filter") or {})}

    # 风控: 实例 risk 有则用, 否则沿用 base
    risk = ov.get("risk") or {}

    def _risk(key: str, default):
        return risk[key] if key in risk and risk[key] is not None else default

    baked_params = ov.get("params") or {}

    return StrategyDef(
        meta=meta,
        basic_filter=basic_filter,
        entry_signals=list(base.entry_signals),
        exit_signals=list(base.exit_signals),
        stop_loss=_risk("stop_loss", base.stop_loss),
        trailing_stop=_risk("trailing_stop", base.trailing_stop),
        trailing_take_profit_activate=_risk(
            "trailing_take_profit_activate", base.trailing_take_profit_activate),
        trailing_take_profit_drawdown=_risk(
            "trailing_take_profit_drawdown", base.trailing_take_profit_drawdown),
        max_hold_days=_risk("max_hold_days", base.max_hold_days),
        alerts=list(base.alerts),
        filter_fn=_bake_params(base.filter_fn, baked_params),
        filter_history_fn=_bake_params(base.filter_history_fn, baked_params),
        lookback_days=base.lookback_days,
        source=instance.get("source", "ai"),
        file_path=None,
        enrich_fn=_bake_params(base.enrich_fn, baked_params),
    )


def config_to_instance(config: dict[str, Any], instance_id: str) -> dict[str, Any]:
    """把扁平配置(name/base_id/params/basic_filter/scoring/order_by/limit/risk)
    包装成实例存储结构(overrides 归拢)。"""
    overrides: dict[str, Any] = {}
    for key in ("params", "basic_filter", "scoring", "risk"):
        if config.get(key):
            overrides[key] = config[key]
    if config.get("order_by"):
        overrides["order_by"] = config["order_by"]
    if config.get("limit") is not None:
        overrides["limit"] = config["limit"]
    return {
        "id": instance_id,
        "name": config.get("name") or instance_id,
        "description": config.get("description", ""),
        "base_id": config.get("base_id"),
        "overrides": overrides,
        "source": "ai",
    }


def register_instances(engine, data_dir: Path) -> int:
    """把所有实例注册进引擎(引擎 extra_loader 钩子调用)。返回成功注册数。"""
    n = 0
    for inst in list_instances(data_dir):
        base_id = inst.get("base_id")
        iid = inst.get("id")
        if not base_id or not iid:
            logger.warning("实例缺 base_id/id, 跳过: %s", inst.get("id"))
            continue
        if not engine.has(base_id):
            logger.warning("实例 %s 的基座 %s 不存在, 跳过", iid, base_id)
            continue
        try:
            engine.register(build_instance_def(engine.get(base_id), inst))
            n += 1
        except Exception as e:
            logger.warning("注册实例 %s 失败: %s", iid, e)
    return n
