'AI 策略配置生成(G3)'
from __future__ import annotations

import json
import logging
from typing import Any

from app.services.ai_provider import generate_ai_text
from app.strategy.strategy_schema import build_config_schema

logger = logging.getLogger(__name__)

_OUTPUT_CONTRACT = '''\
你必须**只**返回一个 JSON 对象(不要多余文字、不要 markdown 代码块围栏), 结构如下:
{
  "name": "策略名(简短中文)",
  "description": "一句话说明这个策略在选什么样的票",
  "base_id": "从下方基座策略里选一个的 id",
  "params": { "基座声明的参数名": 数值 },
  "basic_filter": { "price_min": 数值, "amount_min": 数值, "exclude_st": true, ... },
  "scoring": { "因子列名": 权重数值 },
  "order_by": "score",
  "limit": 选股条数整数,
  "risk": { "stop_loss": 负数, "max_hold_days": 整数, ... }
}
硬规则:
- base_id 必须来自下面的"可选基座策略"。
- params 的键只能是所选基座声明的参数名, 值必须落在其 [min,max] 内。
- basic_filter 的键只能来自"选股过滤字段", 值在给定范围内。
- scoring 的键只能来自"可用打分因子列"。
- risk 的键只能来自"风控字段", 注意 stop_loss 是负数。
- 不确定的可选字段就省略, 不要编造键名。'''


def _render_schema(engine) -> str:
    schema = build_config_schema(engine)
    lines: list[str] = []

    lines.append("## 可选基座策略(base_id 从中选一个)")
    for b in schema["base_strategies"]:
        ps = b.get("params") or []
        if ps:
            pdesc = "; ".join(
                f"{p['id']}({p.get('label', '')} 范围[{p.get('min')},{p.get('max')}] 默认{p.get('default')})"
                for p in ps
            )
        else:
            pdesc = "无可调参数"
        lines.append(f"- {b['id']}: {b.get('name', '')} —— {b.get('description', '')}")
        lines.append(f"    参数: {pdesc}")

    lines.append("\n## 选股过滤字段 basic_filter(键: 说明 / 范围)")
    for k, spec in schema["basic_filter"].items():
        rng = ""
        if spec.get("type") in ("int", "float"):
            rng = f" 范围[{spec.get('min')},{spec.get('max')}]"
        lines.append(f"- {k}: {spec.get('desc', '')}{rng}")
    lines.append(f"- boards: 可多选板块, 枚举 {schema['boards_enum']}")

    lines.append("\n## 可用打分因子列 scoring(键只能取自此表)")
    lines.append("、".join(schema["scoring_columns"]))

    lines.append("\n## 风控字段 risk(键: 说明 / 范围)")
    for k, spec in schema["risk"].items():
        lines.append(f"- {k}: {spec.get('desc', '')} 范围[{spec.get('min')},{spec.get('max')}]")

    lines.append(f"\n## limit: {schema['limit'].get('desc', '')} 范围[{schema['limit'].get('min')},{schema['limit'].get('max')}]")
    return "\n".join(lines)


def build_system_prompt(engine) -> str:
    """从权威 schema 派生系统提示词(与校验器同源)。"""
    return (
        "你是 A 股打板量化平台的策略配置助手。用户会用自然语言描述想要的选股策略, "
        "你的职责是把它翻译成平台能直接执行的**声明式配置**: 选一个内置基座策略, 并在"
        "平台允许的字段/范围内填参数。你**不写任何代码**, 只输出配置 JSON。\n\n"
        f"{_render_schema(engine)}\n\n"
        f"{_OUTPUT_CONTRACT}"
    )


def parse_config_json(text: str) -> dict[str, Any]:
    """从 AI 输出里严格解析出配置 JSON 对象。容忍 ```json 围栏, 但结果必须是 dict。"""
    s = (text or "").strip()
    if s.startswith("```"):
        # 去掉围栏(```json ... ``` 或 ``` ... ```)
        s = s.split("```", 2)[1] if s.count("```") >= 2 else s.strip("`")
        if s.lstrip().lower().startswith("json"):
            s = s.lstrip()[4:]
    # 截取第一个 { 到最后一个 }
    i, j = s.find("{"), s.rfind("}")
    if i == -1 or j == -1 or j < i:
        raise ValueError("AI 输出中未找到 JSON 对象")
    obj = json.loads(s[i:j + 1])
    if not isinstance(obj, dict):
        raise ValueError("AI 输出的 JSON 不是对象")
    return obj


async def generate_strategy_config(
    engine, user_prompt: str, *, data_dir: str | None = None,
) -> dict[str, Any]:
    """调用 DeepSeek(走中间层)生成策略配置 dict。**不做校验/落地**, 交由调用方(G4)。"""
    if not (user_prompt or "").strip():
        raise ValueError("需求描述不能为空")
    messages = [
        {"role": "system", "content": build_system_prompt(engine)},
        {"role": "user", "content": user_prompt.strip()},
    ]
    text = await generate_ai_text(
        messages,
        temperature=0.2,
        max_tokens=1200,
        timeout=120,
        purpose="ai_strategy_config",
        function="AI策略配置生成",
        data_dir=data_dir,
    )
    return parse_config_json(text)


async def refine_strategy_config(
    engine, current_config: dict[str, Any], instruction: str, *, data_dir: str | None = None,
) -> dict[str, Any]:
    """对话式微调: 给当前配置 + 一句指令(如"把止损改成-5%"), 返回更新后的完整配置 dict。

    仍走中间层、仍受同一 schema 约束; 产出经 G2 校验+干跑闸后才落地。
    """
    if not (instruction or "").strip():
        raise ValueError("微调指令不能为空")
    ctx = json.dumps(current_config or {}, ensure_ascii=False)
    messages = [
        {"role": "system", "content": build_system_prompt(engine)},
        {"role": "user", "content": (
            f"这是当前策略配置(JSON):\n{ctx}\n\n"
            f"请按这条指令修改, 并返回**完整的**更新后配置 JSON(保留未提及的字段): {instruction.strip()}"
        )},
    ]
    text = await generate_ai_text(
        messages,
        temperature=0.2,
        max_tokens=1200,
        timeout=120,
        purpose="ai_strategy_config_refine",
        function="AI策略配置微调",
        data_dir=data_dir,
    )
    return parse_config_json(text)
