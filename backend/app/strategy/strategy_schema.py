'AI 策略配置的**单一权威 schema**(第0步)'
from __future__ import annotations

from typing import Any

from app.strategy.custom_signals import ALLOWED_FIELDS

# ── basic_filter: 选股基础过滤面 ────────────────────────────────────
# 键与 engine.py `_apply_basic_filter` 实际消费的一致; 范围是**校验用的合理上下界**
# (拒绝荒谬值), 不是业务默认值。单位见 desc。
BASIC_FILTER_SCHEMA: dict[str, dict[str, Any]] = {
    "price_min":       {"type": "float", "min": 0.0,   "max": 10000.0, "desc": "最低股价(元)"},
    "price_max":       {"type": "float", "min": 0.0,   "max": 10000.0, "desc": "最高股价(元)"},
    "market_cap_min":  {"type": "float", "min": 0.0,   "max": 5e12,    "desc": "最低总市值(元, 如 1e9=10亿)"},
    "market_cap_max":  {"type": "float", "min": 0.0,   "max": 5e12,    "desc": "最高总市值(元)"},
    "float_cap_min":   {"type": "float", "min": 0.0,   "max": 5e12,    "desc": "最低流通市值(元)"},
    "float_cap_max":   {"type": "float", "min": 0.0,   "max": 5e12,    "desc": "最高流通市值(元)"},
    "amount_min":      {"type": "float", "min": 0.0,   "max": 1e12,    "desc": "最低成交额(元, 如 1e7=1000万)"},
    "amount_max":      {"type": "float", "min": 0.0,   "max": 1e12,    "desc": "最高成交额(元)"},
    "turnover_min":    {"type": "float", "min": 0.0,   "max": 100.0,   "desc": "最低换手率(%)"},
    "turnover_max":    {"type": "float", "min": 0.0,   "max": 100.0,   "desc": "最高换手率(%)"},
    "exclude_st":      {"type": "bool",                                "desc": "剔除ST股"},
    "exclude_new_days":{"type": "int",   "min": 0,     "max": 250,     "desc": "剔除上市不足N天的新股"},
    "enabled":         {"type": "bool",                                "desc": "是否启用基础过滤(默认true)"},
}

# boards 是可选市场板块的枚举列表。
BOARD_ENUM: tuple[str, ...] = ("沪主板", "深主板", "创业板", "科创板", "北交所")

# ── 风控字段(StrategyDef 顶层)────────────────────────────────────
RISK_SCHEMA: dict[str, dict[str, Any]] = {
    "stop_loss":                     {"type": "float", "min": -0.5, "max": 0.0,  "desc": "止损(负数, 如 -0.06=-6%)"},
    "trailing_stop":                 {"type": "float", "min": -0.5, "max": 0.0,  "desc": "移动止损(负数)"},
    "trailing_take_profit_activate": {"type": "float", "min": 0.0,  "max": 1.0,  "desc": "移动止盈激活涨幅(正数, 如 0.1=+10%)"},
    "trailing_take_profit_drawdown": {"type": "float", "min": 0.0,  "max": 0.5,  "desc": "移动止盈回撤触发(正数)"},
    "max_hold_days":                 {"type": "int",   "min": 1,    "max": 250,  "desc": "最大持有天数"},
}

# ── scoring / order_by 可引用的列全集 ──────────────────────────────
# = 因子列白名单(custom_signals.ALLOWED_FIELDS) + enrich 注入的外部因子列。
# 已声明的新闻字段由数据源或策略扩展提供。
SCORING_EXTRA_COLUMNS: frozenset[str] = frozenset({
    "news_score_norm",   # 近N日新闻AI情绪归一化分(enrich 注入)
    "news_count",        # 近N日新闻条数
})
SCORING_COLUMNS: frozenset[str] = ALLOWED_FIELDS | SCORING_EXTRA_COLUMNS

# order_by 允许 "score"(打分排序)或任一 scoring 列。
ORDER_BY_ALLOWED: frozenset[str] = SCORING_COLUMNS | {"score"}

# limit(选股条数)合理上界。
LIMIT_SCHEMA: dict[str, Any] = {"type": "int", "min": 1, "max": 500, "desc": "选股条数上限"}


def base_strategies(engine) -> list[dict[str, Any]]:
    """从引擎取所有**内置(builtin)**策略作为 AI 可选的基座, 附其可调 params。

    只暴露 builtin(可信、参数面已声明); 不含 custom/ai(避免 AI 基于用户自定义再套娃)。
    """
    out: list[dict[str, Any]] = []
    for meta in engine.list_strategies():
        if meta.get("source") != "builtin":
            continue
        out.append({
            "id": meta.get("id"),
            "name": meta.get("name"),
            "description": meta.get("description", ""),
            "params": meta.get("params", []),   # 每项含 id/label/type/default/min/max/step
        })
    return out


def build_config_schema(engine) -> dict[str, Any]:
    """组装**完整权威 schema**(供校验器与 AI 提示词共用的单一数据源)。"""
    return {
        "base_strategies": base_strategies(engine),
        "basic_filter": BASIC_FILTER_SCHEMA,
        "boards_enum": list(BOARD_ENUM),
        "risk": RISK_SCHEMA,
        "scoring_columns": sorted(SCORING_COLUMNS),
        "order_by_allowed": sorted(ORDER_BY_ALLOWED),
        "limit": LIMIT_SCHEMA,
    }
