'AI 策略配置的多维校验 + 干跑闸(G2)'
from __future__ import annotations

from typing import Any

from app.strategy.strategy_instances import build_instance_def, config_to_instance
from app.strategy.strategy_schema import (
    BASIC_FILTER_SCHEMA,
    BOARD_ENUM,
    LIMIT_SCHEMA,
    ORDER_BY_ALLOWED,
    RISK_SCHEMA,
    SCORING_COLUMNS,
)


def _is_num(v: Any) -> bool:
    import math
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))   # 拒绝 NaN/Infinity(JSON 允许但会毒化过滤/评分)


def _check_field(name: str, val: Any, spec: dict[str, Any], errors: list[str]) -> None:
    """按 schema spec 校验单个字段的类型 + 范围。None 视为"不设", 跳过。"""
    if val is None:
        return
    t = spec.get("type")
    if t == "bool":
        if not isinstance(val, bool):
            errors.append(f"{name} 应为布尔值")
        return
    if t in ("int", "float"):
        if not _is_num(val):
            errors.append(f"{name} 应为数值")
            return
        if t == "int" and float(val) != int(val):
            errors.append(f"{name} 应为整数")
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None and val < lo:
            errors.append(f"{name} 不能小于 {lo}")
        if hi is not None and val > hi:
            errors.append(f"{name} 不能大于 {hi}")


def validate_config(engine, config: dict[str, Any]) -> tuple[bool, list[str]]:
    """多维校验配置。返回 (ok, errors)。"""
    errors: list[str] = []

    # ① base_id
    base_id = config.get("base_id")
    if not base_id or not engine.has(base_id):
        errors.append(f"base_id 无效或不存在: {base_id!r}")
        return False, errors  # 无基座无法继续校验 params
    base = engine.get(base_id)
    if base.source != "builtin":
        errors.append(f"base_id {base_id} 不是内置基座策略, 不可作为基座")
        return False, errors

    # name
    if not str(config.get("name") or "").strip():
        errors.append("缺少策略名称 name")

    # ② params: 必须是基座声明的参数, 且在其范围内
    declared = {p["id"]: p for p in base.meta.get("params", [])}
    for k, v in (config.get("params") or {}).items():
        if k not in declared:
            errors.append(f"参数 {k} 不是基座 {base_id} 的合法参数(可选: {sorted(declared)})")
        else:
            _check_field(f"参数 {k}", v, declared[k], errors)

    # ③ basic_filter
    for k, v in (config.get("basic_filter") or {}).items():
        if k == "boards":
            if not isinstance(v, list) or any(b not in BOARD_ENUM for b in v):
                errors.append(f"boards 必须是枚举子集: {list(BOARD_ENUM)}")
            continue
        spec = BASIC_FILTER_SCHEMA.get(k)
        if spec is None:
            errors.append(f"basic_filter 键 {k} 非法(可选: {sorted(BASIC_FILTER_SCHEMA)})")
        else:
            _check_field(f"basic_filter.{k}", v, spec, errors)

    # ④ scoring: 列在因子白名单, 权重数值
    for k, v in (config.get("scoring") or {}).items():
        if k not in SCORING_COLUMNS:
            errors.append(f"scoring 列 {k} 不在因子白名单内")
        elif not _is_num(v):
            errors.append(f"scoring.{k} 权重应为数值")

    # ⑤ order_by / limit
    ob = config.get("order_by")
    if ob is not None and ob not in ORDER_BY_ALLOWED:
        errors.append(f"order_by {ob} 非法(须为 score 或某因子列)")
    if config.get("limit") is not None:
        _check_field("limit", config["limit"], LIMIT_SCHEMA, errors)

    # ⑥ risk
    for k, v in (config.get("risk") or {}).items():
        spec = RISK_SCHEMA.get(k)
        if spec is None:
            errors.append(f"risk 键 {k} 非法(可选: {sorted(RISK_SCHEMA)})")
        else:
            _check_field(f"risk.{k}", v, spec, errors)

    return (not errors), errors


def dry_run_check(engine, config: dict[str, Any], as_of) -> tuple[bool, str, int]:
    """干跑闸: 用配置临时实例化, 在 as_of 跑一次选股。

    返回 (ok, reason, picked)。报错 / 选出 0 只 → 拒(reason 说明)。
    """
    from uuid import uuid4
    dryrun_id = f"__dryrun_{uuid4().hex[:8]}__"   # 每次唯一, 并发干跑互不覆盖(评审P2-3)
    base = engine.get(config["base_id"])
    inst = config_to_instance(config, dryrun_id)
    try:
        engine.register(build_instance_def(base, inst))
    except Exception as e:
        return False, f"实例化失败: {e}", 0
    try:
        res = engine.run(dryrun_id, as_of)
    except Exception as e:
        return False, f"干跑异常: {e}", 0
    finally:
        engine.unregister(dryrun_id)
    if res.total == 0:
        return False, "干跑选出 0 只(过滤过严或当日无匹配)", 0
    return True, "", res.total
