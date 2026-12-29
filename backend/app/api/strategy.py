"""策略 API 路由 — HTTP 请求 → 调用策略模块 → 返回响应。

只做胶水，不含业务逻辑。
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, field_validator

# 策略ID白名单: 只允许小写字母/数字/下划线, ≤40 —— 防路径穿越+任意文件名(AI保存写.py)
_STRATEGY_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")

from app.strategy import config as strategy_config
from app.strategy import strategy_instances
from app.strategy.ai_strategy_builder import generate_strategy_config, refine_strategy_config
from app.strategy.engine import StrategyDef, StrategyEngine
from app.strategy.monitor import StrategyMonitorService
from app.strategy.strategy_validator import dry_run_check, validate_config

router = APIRouter(prefix="/api/strategies", tags=["strategies"])

# ── Helpers ──────────────────────────────────────────────────────────


def _get_engine(request: Request) -> StrategyEngine:
    engine = getattr(request.app.state, "strategy_engine", None)
    if not engine:
        raise HTTPException(status_code=503, detail="策略引擎未初始化")
    return engine


def _get_monitor(request: Request) -> StrategyMonitorService:
    mon = getattr(request.app.state, "strategy_monitor", None)
    if not mon:
        raise HTTPException(status_code=503, detail="策略监控未初始化")
    return mon


def _data_dir(request: Request) -> Path:
    return request.app.state.repo.store.data_dir


def _safe(result_dict: dict) -> dict:
    rows = result_dict.get("rows", [])
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, float) and not math.isfinite(v):
                r[k] = None
    return result_dict


def _strategy_detail(s: StrategyDef, overrides: dict | None = None) -> dict:
    """策略详情（含用户覆盖）"""
    bf = {**s.basic_filter}
    scoring = dict(s.meta.get("scoring", {}))
    params_defaults = {p["id"]: p["default"] for p in s.meta.get("params", [])}

    if overrides:
        if overrides.get("basic_filter"):
            bf.update(overrides["basic_filter"])
        if overrides.get("scoring"):
            scoring.update(overrides["scoring"])
        # 用户保存的参数覆盖默认值: 合并进 params_defaults, 前端据此回显
        if overrides.get("params"):
            params_defaults.update(overrides["params"])

    # 名称/描述可被用户覆盖
    name = overrides.get("name", s.meta.get("name", "")) if overrides else s.meta.get("name", "")
    description = overrides.get("description", s.meta.get("description", "")) if overrides else s.meta.get("description", "")

    return {
        "id": s.meta["id"],
        "name": name or s.meta.get("name", ""),
        "description": description or s.meta.get("description", ""),
        "tags": s.meta.get("tags", []),
        "source": s.source,
        "version": s.meta.get("version", "1.0.0"),
        "basic_filter": bf,
        "params": s.meta.get("params", []),
        "params_defaults": params_defaults,
        "scoring": scoring,
        "entry_signals": s.entry_signals,
        "exit_signals": s.exit_signals,
        "stop_loss": overrides.get("stop_loss", s.stop_loss) if overrides else s.stop_loss,
        "take_profit": getattr(s, "take_profit", None),
        "trailing_stop": getattr(s, "trailing_stop", None),
        "trailing_take_profit_activate": getattr(s, "trailing_take_profit_activate", None),
        "trailing_take_profit_drawdown": getattr(s, "trailing_take_profit_drawdown", None),
        "max_hold_days": overrides.get("max_hold_days", s.max_hold_days) if overrides else s.max_hold_days,
        "alerts": s.alerts,
        "order_by": s.meta.get("order_by", "score"),
        "descending": s.meta.get("descending", True),
        "limit": s.meta.get("limit", 30),
        "display_limit": overrides.get("display_limit") if overrides and "display_limit" in overrides else None,
    }


# ── Request Models ───────────────────────────────────────────────────


class RunRequest(BaseModel):
    strategy_id: str
    as_of: date | None = None
    pool: list[str] | None = None
    params: dict | None = None


class RunAllRequest(BaseModel):
    as_of: date | None = None


class SaveConfigRequest(BaseModel):
    strategy_id: str
    overrides: dict


class MonitorStartRequest(BaseModel):
    strategy_id: str


# ── 列表 / 详情 ─────────────────────────────────────────────────────


@router.get("")
def list_strategies(request: Request):
    engine = _get_engine(request)
    data_dir = _data_dir(request)
    all_overrides = strategy_config.list_overrides(data_dir)

    result = []
    for meta in engine.list_strategies():
        sid = meta["id"]
        s = engine.get(sid)
        overrides = all_overrides.get(sid)
        result.append(_strategy_detail(s, overrides))
    return {"strategies": result}


@router.get("/{strategy_id}")
def get_strategy(strategy_id: str, request: Request):
    engine = _get_engine(request)
    try:
        s = engine.get(strategy_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    overrides = strategy_config.load_override(_data_dir(request), strategy_id)
    return _strategy_detail(s, overrides or None)


# ── 执行选股 ─────────────────────────────────────────────────────────


@router.post("/run")
def run_strategy(req: RunRequest, request: Request):
    engine = _get_engine(request)
    data_dir = _data_dir(request)

    # 读取用户覆盖配置
    overrides = strategy_config.load_override(data_dir, req.strategy_id)
    params = req.params or {}
    # 合并用户保存的策略参数
    if overrides.get("params"):
        merged = dict(overrides["params"])
        merged.update(params)  # 请求里的优先
        params = merged

    # 确定日期
    as_of = req.as_of
    if not as_of:
        from app.services.screener import ScreenerService
        svc = ScreenerService(request.app.state.repo)
        as_of = svc.latest_date()
    if not as_of:
        raise HTTPException(status_code=400, detail="无可用数据日期")

    try:
        result = engine.run(
            req.strategy_id, as_of,
            pool=req.pool,
            params=params,
            overrides=overrides or None,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e

    return _safe(asdict(result))


@router.post("/run-all")
def run_all(req: RunAllRequest, request: Request):
    engine = _get_engine(request)
    data_dir = _data_dir(request)

    as_of = req.as_of
    if not as_of:
        from app.services.screener import ScreenerService
        svc = ScreenerService(request.app.state.repo)
        as_of = svc.latest_date()
    if not as_of:
        return {"as_of": None, "results": {}}

    all_overrides = strategy_config.list_overrides(data_dir)
    results: dict[str, dict] = {}
    for sid, result in engine.run_all(as_of, overrides_map=all_overrides).items():
        results[sid] = {"total": result.total, "as_of": str(as_of)}

    return {"as_of": str(as_of), "results": results}


# ── 配置持久化 ───────────────────────────────────────────────────────


@router.post("/config")
def save_config(req: SaveConfigRequest, request: Request):
    engine = _get_engine(request)
    if not engine.has(req.strategy_id):
        raise HTTPException(status_code=404, detail=f"策略 {req.strategy_id} 不存在")

    # 剥离与策略默认值相同的字段，只保存用户真正修改过的值
    overrides = _strip_defaults(req.strategy_id, req.overrides, engine)

    strategy_config.save_override(_data_dir(request), req.strategy_id, overrides)
    return {"ok": True}


def _strip_defaults(strategy_id: str, overrides: dict, engine) -> dict:
    '剥离与策略默认值相同的字段，避免默认值被固化到 override 中'
    s = engine.get(strategy_id)
    result = dict(overrides)

    # 处理 basic_filter: 只保留与策略默认值不同的键
    bf = result.get("basic_filter")
    if bf and isinstance(bf, dict):
        default_bf = s.basic_filter if s else {}
        stripped_bf = {}
        for k, v in bf.items():
            default_val = default_bf.get(k)
            # 保留与默认值不同的键，以及没有默认值的键
            if k not in default_bf or v != default_val:
                stripped_bf[k] = v
        if stripped_bf:
            result["basic_filter"] = stripped_bf
        else:
            del result["basic_filter"]

    return result


@router.delete("/config/{strategy_id}")
def reset_config(strategy_id: str, request: Request):
    strategy_config.delete_override(_data_dir(request), strategy_id)
    return {"ok": True}


# ── AI 提供方状态 ─────────────────────────────────────────────────────

@router.get("/ai/status")
def ai_status(request: Request):
    """Check whether the selected AI provider is configured."""
    from app import secrets_store
    from app.services.ai_provider import ai_configured, current_ai_model, current_ai_provider

    has_key = bool(secrets_store.get_ai_key())
    model = current_ai_model()
    provider = current_ai_provider()
    return {
        "configured": ai_configured(provider) and bool(model or provider == "codex_cli"),
        "has_key": has_key,
        "has_model": bool(model),
        "provider": provider,
    }


@router.get("/{strategy_id}/source")
def get_strategy_source(strategy_id: str, request: Request):
    """获取策略源文件内容（用于 AI 修改）"""

    # 先查 StrategyEngine 获取文件路径
    engine = _get_engine(request)
    try:
        s = engine.get(strategy_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")

    path = s.file_path
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="策略源文件不存在")

    return {"code": path.read_text(encoding="utf-8"), "source": s.source}


@router.post("/ai/test")
async def ai_test(request: Request):
    'Send a small prompt through the selected AI provider.'
    from app.services.ai_provider import current_ai_model, current_ai_provider, generate_ai_text

    try:
        text = await generate_ai_text(
            [{"role": "user", "content": "Reply exactly: OK"}],
            temperature=0,
            max_tokens=200,
            timeout=60,
        )
        return {"ok": True, "model": current_ai_model() or current_ai_provider(), "response": text[:80]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── AI 策略配置(声明式, 不写代码 —— 已彻底移除旧的"生成/保存代码"路径)────
# 端点在 /api/strategies/* 下 = 中间件天然仅管理员会话可访问(前端 Bearer → 403)。

class AIConfigGenerateRequest(BaseModel):
    """把白话需求交给 DeepSeek 翻译成声明式配置(仅预览, 不落地)。"""
    prompt: str


class AIConfigRefineRequest(BaseModel):
    """对话式微调当前配置(仅预览, 不落地)。"""
    config: dict
    instruction: str


class AIConfigSaveRequest(BaseModel):
    """保存 AI 生成的配置为一个新命名策略实例。"""
    strategy_id: str
    name: str = ""
    config: dict

    @field_validator("strategy_id")
    @classmethod
    def _vid(cls, v: str) -> str:
        if not _STRATEGY_ID_RE.match(v or ""):
            raise ValueError("strategy_id 只允许小写字母/数字/下划线, ≤40 位")
        return v


def _latest_date(request: Request):
    from app.services.screener import ScreenerService
    return ScreenerService(request.app.state.repo).latest_date()


def _config_preview(engine, request: Request, config: dict) -> dict:
    """对配置跑 多维校验 + 干跑闸, 返回统一预览结构(不落地)。"""
    ok, errors = validate_config(engine, config)
    dry = {"ok": None, "reason": "未干跑(先修正校验错误)", "picked": 0}
    if ok:
        as_of = _latest_date(request)
        if as_of:
            d_ok, reason, picked = dry_run_check(engine, config, as_of)
            dry = {"ok": d_ok, "reason": reason, "picked": picked}
    return {"config": config, "valid": ok, "errors": errors, "dry_run": dry}


@router.post("/ai/config/generate")
async def ai_config_generate(req: AIConfigGenerateRequest, request: Request):
    """需求 → DeepSeek 生成配置 → 多维校验 + 干跑闸 → 返回预览(不落地)。"""
    engine = _get_engine(request)
    data_dir = _data_dir(request)
    try:
        config = await generate_strategy_config(engine, req.prompt, data_dir=str(data_dir))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}") from e
    return _config_preview(engine, request, config)


@router.post("/ai/config/refine")
async def ai_config_refine(req: AIConfigRefineRequest, request: Request):
    """当前配置 + 一句指令 → DeepSeek 微调 → 校验+干跑 → 返回预览(不落地)。"""
    engine = _get_engine(request)
    data_dir = _data_dir(request)
    try:
        config = await refine_strategy_config(
            engine, req.config, req.instruction, data_dir=str(data_dir))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"AI 微调失败: {e}") from e
    return _config_preview(engine, request, config)


@router.post("/ai/config/save")
def ai_config_save(req: AIConfigSaveRequest, request: Request):
    """校验 + 干跑闸通过后, 存为新命名策略实例并热重载引擎。"""
    engine = _get_engine(request)
    data_dir = _data_dir(request)
    if engine.has(req.strategy_id):
        raise HTTPException(status_code=409, detail=f"策略 id 已存在: {req.strategy_id}")

    config = dict(req.config or {})
    if req.name:
        config["name"] = req.name

    ok, errors = validate_config(engine, config)
    if not ok:
        raise HTTPException(status_code=400, detail={"msg": "配置未通过校验", "errors": errors})

    as_of = _latest_date(request)
    if as_of:
        d_ok, reason, _picked = dry_run_check(engine, config, as_of)
        if not d_ok:
            raise HTTPException(status_code=400, detail=f"干跑闸未通过: {reason}")

    instance = strategy_instances.config_to_instance(config, req.strategy_id)
    strategy_instances.save_instance(data_dir, instance)
    engine.reload()   # extra_loader 会重新注册所有实例, 使新策略立即可见
    if not engine.has(req.strategy_id):
        strategy_instances.delete_instance(data_dir, req.strategy_id)
        engine.reload()
        raise HTTPException(status_code=500, detail="实例保存后加载失败, 已回滚")
    return {"ok": True, "id": req.strategy_id}


@router.delete("/{strategy_id}")
def delete_strategy(strategy_id: str, request: Request):
    """删除自定义策略 — 清除 .py 文件 + overrides + 热重载。内置策略不可删除。"""

    engine = _get_engine(request)
    try:
        s = engine.get(strategy_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"策略 {strategy_id} 不存在")

    if s.source == "builtin":
        raise HTTPException(status_code=403, detail="内置策略不可删除")

    # 删除策略文件(AI 命名实例无 .py, file_path=None; 改删实例 JSON)
    if s.file_path and s.file_path.exists():
        s.file_path.unlink()
    data_dir = _data_dir(request)
    if s.source == "ai":
        strategy_instances.delete_instance(data_dir, strategy_id)

    # 删除 overrides
    override_path = data_dir / "user_data" / "strategy_overrides" / f"{strategy_id}.json"
    if override_path.exists():
        override_path.unlink()

    # 热重载
    engine.reload()
    return {"ok": True}


# ── 监控 ─────────────────────────────────────────────────────────────
# 注: 策略监控已统一迁移到 MonitorRuleEngine (监控通知页), 旧的 start/stop/status
# 路由已移除。StrategyMonitorService 类保留 (其 _check_signals 被 MonitorRuleEngine 复用)。


# ── 热重载 ───────────────────────────────────────────────────────────


@router.post("/reload")
def reload_strategies(request: Request):
    engine = _get_engine(request)
    engine.reload()
    return {"ok": True, "count": len(engine.list_strategies())}
