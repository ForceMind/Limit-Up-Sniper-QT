from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
import tempfile
import tomllib
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from app import secrets_store
from app.config import settings


logger = logging.getLogger(__name__)

OPENAI_COMPAT_PROVIDER = "openai_compat"
CODEX_CLI_PROVIDER = "codex_cli"
CODEX_DEFAULT_COMMAND = "codex"
CODEX_SERVICE_TIER_FALLBACK = "fast"
CODEX_SUPPORTED_SERVICE_TIERS = {"fast", "flex"}


API_STYLE_CHAT = "chat"
API_STYLE_RESPONSES = "responses"
API_STYLES = {API_STYLE_CHAT, API_STYLE_RESPONSES}


_AI_ACCOUNT_CONCURRENCY = 20
_ai_concurrency_sem = asyncio.Semaphore(_AI_ACCOUNT_CONCURRENCY)

Message = dict[str, str]

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def current_ai_provider() -> str:
    return secrets_store.get_ai_config("ai_provider", settings.ai_provider) or OPENAI_COMPAT_PROVIDER


def current_ai_model() -> str:
    if current_ai_provider() == CODEX_CLI_PROVIDER:
        return normalize_codex_model(str(secrets_store.load().get("ai_model") or ""))
    return secrets_store.get_ai_config("ai_model", settings.ai_model)


def current_api_style() -> str:
    """OpenAI 兼容通道的调用口径; 非法/缺省值一律退回 chat(向后兼容旧配置)。"""
    value = str(
        secrets_store.get_ai_config("ai_api_style", getattr(settings, "ai_api_style", ""))
        or ""
    ).strip().lower()
    return value if value in API_STYLES else API_STYLE_CHAT


def current_ai_sequential() -> bool:
    'AI 调用是否串行(一条接一条)'
    cfg = getattr(settings, "ai_sequential", None)
    # 未在 .env/settings 显式给值 → 按口径推断; 给了则以它为准
    default = (current_api_style() == API_STYLE_RESPONSES) if cfg is None else bool(cfg)
    raw = secrets_store.get_ai_config("ai_sequential", None)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    value = str(raw).strip().lower()
    if value in {"true", "1", "yes", "on", "是"}:
        return True
    if value in {"false", "0", "no", "off", "否"}:
        return False
    return default


THINKING_EFFORTS = {"low", "high", "max"}
THINKING_OFF = "off"
THINKING_UPSTREAM_DEFAULT = ""


THINKING_HEADROOM_TOKENS = 24000


def current_thinking_effort() -> str:
    '思考强度: "off" / low / high / max / ""(跟随上游默认)'
    value = str(secrets_store.get_ai_config("ai_thinking_effort", "") or "").strip().lower()
    if value in THINKING_EFFORTS or value == THINKING_OFF:
        return value
    return THINKING_UPSTREAM_DEFAULT


def thinking_enabled() -> bool:
    """当前配置下模型是否会思考(未显式关闭即为会 —— 上游默认开启)。"""
    return current_thinking_effort() != THINKING_OFF


def thinking_request_kwargs(*, thinking_off: bool = False) -> dict:
    """把思考强度翻译成下发参数; 跟随上游默认时**什么都不传**。

    `thinking_off=True` 用于 A2 的降级重试(这一次强制不思考)。
    """
    effort = THINKING_OFF if thinking_off else current_thinking_effort()
    if effort == THINKING_OFF:
        # OpenAI 口径关闭思考用 extra_body 的 thinking 开关(文档原文
        # `{"thinking": {"type": "enabled/disabled"}}`); reasoning_effort 只收
        # low/high/max, **没有** none —— none 是 Anthropic 口径 reasoning.effort 的值。
        return {"extra_body": {"thinking": {"type": "disabled"}}}
    if effort in THINKING_EFFORTS:
        return {"reasoning_effort": effort}
    return {}


def wire_max_tokens(content_budget: int, *, thinking_off: bool = False) -> int:
    '把**正文预算**换算成下发给上游的 max_tokens(思考开启时补 headroom)'
    if content_budget <= 0:                       # ≤0 ⇒ 不设上限(见 token_limit_kwargs)
        return content_budget
    if current_api_style() != API_STYLE_CHAT:
        return content_budget
    if thinking_off:
        return content_budget
    return content_budget + (THINKING_HEADROOM_TOKENS if thinking_enabled() else 0)


def token_limit_kwargs(content_budget: int, *, key: str = "max_tokens",
                       thinking_off: bool = False) -> dict:
    '算出下发的 token 上限参数; **预算 ≤0 时整个参数不传**(= 不设上限)'
    limit = wire_max_tokens(content_budget, thinking_off=thinking_off)
    return {key: limit} if limit and limit > 0 else {}


_STREAM_CACHE_CHUNK = 3           # 回放时每片字符数
_STREAM_CACHE_DELAY = 0.03        # 每片间隔秒


_STREAM_CACHE_INITIAL_DELAY = 1.2


def stream_cache_lookup(data_dir, messages: Sequence[Message], *,
                        force_refresh: bool = False,
                        ttl_s: float | None = None) -> dict | None:
    """查流式分析缓存; `force_refresh=True`(用户点"重新分析")直接跳过。"""
    if not data_dir or force_refresh or is_codex_cli_provider():
        return None
    try:
        from app.services import ai_cache
        return ai_cache.get_stream_entry(
            data_dir, current_ai_model(), list(messages),
            ttl_s=ai_cache.STREAM_TTL if ttl_s is None else ttl_s)
    except Exception:
        return None


def stream_cache_store(data_dir, messages: Sequence[Message], text: str, *,
                       function: str = "", purpose: str = "") -> None:
    if not data_dir or not text:
        return
    try:
        from app.services import ai_cache
        ai_cache.put(data_dir, current_ai_model(), list(messages), text,
                     function=function, purpose=purpose)
    except Exception as e:
        logger.debug("流式缓存写入跳过: %s", e)


async def replay_cached_text(text: str, *, paced: bool = True) -> AsyncIterator[str]:
    '把缓存正文按打字机节奏重放成 delta'
    if not text:
        return
    if not paced:


        yield text
        return
    await asyncio.sleep(_STREAM_CACHE_INITIAL_DELAY)   # 起步"思考感", 见常量注释
    for i in range(0, len(text), _STREAM_CACHE_CHUNK):
        yield text[i:i + _STREAM_CACHE_CHUNK]
        await asyncio.sleep(_STREAM_CACHE_DELAY)


def current_codex_command() -> str:
    return normalize_codex_command(
        secrets_store.get_ai_config("ai_codex_command", settings.ai_codex_command),
        strict=False,
    )


def is_codex_cli_provider(provider: str | None = None) -> bool:
    return (provider or current_ai_provider()) == CODEX_CLI_PROVIDER


def normalize_codex_model(model: str) -> str:
    value = model.strip()
    aliases = {
        "gpt5": "gpt-5",
        "gpt5.5": "gpt-5.5",
    }
    return aliases.get(value.lower(), value)


def normalize_codex_command(command: str | None, *, strict: bool = True) -> str:
    value = (command or "").strip()
    if not value or value.lower() == CODEX_DEFAULT_COMMAND:
        return CODEX_DEFAULT_COMMAND
    if strict:
        raise ValueError("Codex CLI 仅支持使用默认 codex 命令自动解析, 不支持自定义可执行路径")
    return CODEX_DEFAULT_COMMAND


def normalize_openai_base_url(url: str) -> str:
    """Return the OpenAI-compatible base URL expected by the OpenAI SDK."""
    base = (url or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")].rstrip("/")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return base


def codex_cli_available() -> bool:
    try:
        _codex_base_command()
        return True
    except RuntimeError:
        return False


def ai_configured(provider: str | None = None) -> bool:
    provider = provider or current_ai_provider()
    if is_codex_cli_provider(provider):
        return codex_cli_available()
    return bool(secrets_store.get_ai_key())


async def _budget_gate(purpose: str, function: str, data_dir: str | None) -> None:

    dd = data_dir or _resolve_data_dir()
    if not dd:
        return
    import asyncio as _aio

    from app.services import ai_budget
    ok, why = await _aio.to_thread(ai_budget.check, dd, purpose=purpose, function=function)
    if not ok:
        logger.error("AI 调用被额度闸拒绝: %s (purpose=%s function=%s)", why, purpose, function)
        raise ai_budget.BudgetExceeded(why)


async def generate_ai_text(
    messages: Sequence[Message],
    *,
    temperature: float = 0.3,
    max_tokens: int = 3000,
    timeout: float = 180.0,
    purpose: str = "",
    function: str = "",
    data_dir: str | None = None,
) -> str:
    'Return a complete AI response from the currently configured provider.'
    await _budget_gate(purpose, function, data_dir)
    if is_codex_cli_provider():
        return await _run_codex_cli(messages, max_tokens=max_tokens, timeout=max(timeout, 600.0))
    try:
        return await _run_openai_once(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            purpose=purpose,
            function=function,
            data_dir=data_dir,
        )
    except Exception as exc:
        if not _is_thinking_budget_failure_sync(exc):
            raise
        logger.warning("AI 非流式空正文(疑似思考吃光预算), 降级为关闭思考重试一次: %s", exc)
    return await _run_openai_once(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        purpose=purpose,
        function=f"{function}(降级重试)" if function else "(降级重试)",
        data_dir=data_dir,
        thinking_off=True,
    )


def _is_thinking_budget_failure_sync(exc: Exception) -> bool:
    '非流式版判据: `_run_openai_once` 抛的"只返回了思考内容"那条'
    msg = str(exc)
    return "只返回了思考内容" in msg and "finish_reason=length" in msg


async def stream_ai_text(
    messages: Sequence[Message],
    *,
    temperature: float = 0.5,
    max_tokens: int = 4000,
    timeout: float = 180.0,
    purpose: str = "",
    function: str = "",
    data_dir: str | None = None,
) -> AsyncIterator[str]:
    'Yield text deltas from the configured provider.'
    if not ai_configured():
        raise RuntimeError("AI API Key 未配置, 请在设置页配置")
    # 额度闸也必须收在流式出口上 —— 个股诊断/复盘走的正是这条路, 只拦非流式
    # 等于给失控留了半扇门(而且流式不写审计, 更难事后发现)。
    await _budget_gate(purpose, function, data_dir)

    if is_codex_cli_provider():
        yield await _run_codex_cli(messages, max_tokens=max_tokens, timeout=max(timeout, 600.0))
        return

    if current_api_style() == API_STYLE_RESPONSES:
        async for chunk in _stream_responses(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
        ):
            yield chunk
        return


    produced_any = False
    try:
        async for chunk in _stream_openai(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            purpose=purpose,
            function=function,
            data_dir=data_dir,
        ):
            produced_any = True
            yield chunk
        return
    except Exception as exc:
        if produced_any or not _is_thinking_budget_failure(exc):
            raise
        logger.warning("AI 流式零产出(疑似思考吃光预算), 降级为关闭思考重试一次: %s", exc)

    yield _THINKING_FALLBACK_NOTICE
    async for chunk in _stream_openai(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
            purpose=purpose,
            function=function,
            data_dir=data_dir,
        thinking_off=True,
    ):
        yield chunk


_THINKING_FALLBACK_NOTICE = "> ⚠️ 本次模型思考超出预算，已自动降级为「不思考」模式重新生成。\n\n"


def _is_thinking_budget_failure(exc: Exception) -> bool:
    '判断异常是否是"思考吃光预算导致零正文"'
    msg = str(exc)
    return "只返回了思考内容" in msg and "length" in msg


async def _run_openai_once(
    messages: Sequence[Message],
    *,
    temperature: float,
    max_tokens: int,
    timeout: float,
    purpose: str = "",
    function: str = "",
    data_dir: str | None = None,
    thinking_off: bool = False,
) -> str:
    ai_key = secrets_store.get_ai_key()
    if not ai_key:
        raise RuntimeError("AI API Key 未配置, 请在设置页配置")

    # ⚠️ client 建在**缓存检查之后** —— 原来建在前面, 命中缓存直接 return 时它连用都
    # 没用就泄漏了。见下方 finally 里的关闭说明。
    model = current_ai_model()
    import time as _time
    _t0 = _time.perf_counter()
    _pt = _ct = 0
    _cache_hit = _cache_miss = 0
    _err = ""
    content = ""


    _dd_cache = data_dir or _resolve_data_dir()
    if _dd_cache and temperature <= 0.3:
        try:
            from app.services import ai_cache
            _entry = ai_cache.get_fresh_entry(_dd_cache, model, list(messages))
            if _entry is not None and _entry.get("content") is not None:
                _hit = _entry["content"]
                from app.services import ai_audit
                # 透传降级来源: 命中的若是 A2 降级重试写下的内容, 审计里必须看得出来。
                # 否则"降级"只在原始那一次留了痕, 之后每一次命中都成了无痕的静默降级。
                _src = str(_entry.get("function") or "")
                _tag = "(缓存命中)" + ("[降级重试内容]" if "降级重试" in _src else "")
                ai_audit.record(_dd_cache, purpose=purpose, function=(function + _tag),
                                model=model, prompt_tokens=0, completion_tokens=0,
                                duration_ms=0, response_summary=_hit[:200], ok=True)
                return _hit
        except Exception:
            pass
    client = _openai_client(ai_key, timeout)
    await _ai_concurrency_sem.acquire()
    try:
        if current_api_style() == API_STYLE_RESPONSES:
            # 该口径只支持流式 → 非流式调用方(新闻分析等)内部收流再整段返回。
            # 代价: 网关流式响应不带 usage, token 数记 0(审计里花费按 0 计)。
            parts: list[str] = []
            async for _delta in _stream_responses(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                client=client,
            ):
                parts.append(_delta)
            content = "".join(parts).strip()
        else:
            resp = await client.chat.completions.create(
                model=model,
                messages=list(messages),
                temperature=temperature,
                # 正文预算 → 下发上限(补思考 headroom); 预算≤0 时整个参数不传
                **token_limit_kwargs(max_tokens, thinking_off=thinking_off),
                **thinking_request_kwargs(thinking_off=thinking_off),
            )
            usage = getattr(resp, "usage", None)
            if usage:
                _pt = getattr(usage, "prompt_tokens", 0) or 0
                _ct = getattr(usage, "completion_tokens", 0) or 0


                _hit = getattr(usage, "prompt_cache_hit_tokens", None)
                _miss = getattr(usage, "prompt_cache_miss_tokens", None)
                _cache_hit = int(_hit) if _hit is not None else 0
                _cache_miss = int(_miss) if _miss is not None else 0
            content = (resp.choices[0].message.content or "").strip() if resp.choices else ""
            if not content:


                _msg = resp.choices[0].message if resp.choices else None
                _reasoning = getattr(_msg, "reasoning_content", None) if _msg else None
                _fr = getattr(resp.choices[0], "finish_reason", None) if resp.choices else None
                if _reasoning:
                    raise RuntimeError(
                        f"AI 只返回了思考内容、没有正文(finish_reason={_fr}): 推理模型的"
                        "正文在 message.content, 思考在 reasoning_content —— 若 "
                        "finish_reason 是 length, 多半是 max_tokens 被思考过程吃光")
                raise RuntimeError(
                    f"AI 返回空内容(finish_reason={_fr}, completion_tokens={_ct}): "
                    "可能是模型名不被上游接受、内容被安全策略拦截, 或额度/权限问题")
        # 写缓存(低温度确定性请求)
        if content and _dd_cache and temperature <= 0.3:
            try:
                from app.services import ai_cache
                ai_cache.put(_dd_cache, model, list(messages), content,
                             function=function, purpose=purpose)
            except Exception:
                pass
    except Exception as e:
        _err = str(e)
        raise
    finally:
        _ai_concurrency_sem.release()


        try:
            await client.close()
        except Exception:      # 关闭失败不该影响调用结果, 更不该盖掉上面的真异常
            pass
        _dd = data_dir or _resolve_data_dir()
        if _dd and (purpose or function):
            try:
                from app.services import ai_audit
                _last_user = next((m.get("content", "") for m in reversed(list(messages))
                                   if m.get("role") == "user"), "")
                ai_audit.record(
                    _dd, purpose=purpose, function=function, model=model,
                    prompt_tokens=_pt, completion_tokens=_ct,
                    cache_hit_tokens=_cache_hit, cache_miss_tokens=_cache_miss,
                    duration_ms=int((_time.perf_counter() - _t0) * 1000),
                    request_summary=str(_last_user), response_summary=content,
                    ok=not _err, error=_err,
                )
            except Exception:
                pass
    return content


async def probe_thinking_effort(
    messages: Sequence[Message],
    *,
    effort: str | None = None,
    thinking: bool | None = None,
    temperature: float = 0.3,
    max_tokens: int = 2000,
    timeout: float = 240.0,
) -> dict:

    import time as _t

    ai_key = secrets_store.get_ai_key()
    if not ai_key:
        raise RuntimeError("AI API Key 未配置, 请在设置页配置")
    client = _openai_client(ai_key, timeout)
    kwargs: dict = {}
    if effort:
        kwargs["reasoning_effort"] = effort
    if thinking is not None:
        kwargs["extra_body"] = {"thinking": {"type": "enabled" if thinking else "disabled"}}

    t0 = _t.perf_counter()
    reasoning_chars = content_chars = n_chunks = 0
    finish_reasons: set[str] = set()
    content_parts: list[str] = []
    usage: dict = {}
    err = ""
    try:
        stream = await client.chat.completions.create(
            model=current_ai_model(), messages=list(messages),


            temperature=temperature, stream=True,


            **({"max_tokens": max_tokens} if max_tokens and max_tokens > 0 else {}),
            # 要 usage 才能**精确**回答"max_tokens 是否包含思考 token"(文档没写)。
            # 靠字数换算 token 是推断不是测量 —— 这个问题的答案决定全项目 max_tokens
            # 要不要重新标定, 不能靠估。
            stream_options={"include_usage": True}, **kwargs)
        async for chunk in stream:
            n_chunks += 1
            u = getattr(chunk, "usage", None)
            if u:                                   # 带 usage 的那个 chunk 没有 choices
                det = getattr(u, "completion_tokens_details", None)
                usage = {
                    "prompt_tokens": getattr(u, "prompt_tokens", None),
                    "completion_tokens": getattr(u, "completion_tokens", None),
                    "total_tokens": getattr(u, "total_tokens", None),
                    "reasoning_tokens": getattr(det, "reasoning_tokens", None) if det else None,
                }
            choice = chunk.choices[0] if chunk.choices else None
            if choice is None:
                continue
            if getattr(choice, "finish_reason", None):
                finish_reasons.add(str(choice.finish_reason))
            d = choice.delta
            if not d:
                continue
            r = getattr(d, "reasoning_content", None)
            if r:
                reasoning_chars += len(r)
            if d.content:
                content_chars += len(d.content)
                content_parts.append(d.content)
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:300]
    finally:
        try:
            await client.close()
        except Exception:
            pass

    body = "".join(content_parts)
    return {
        "effort": effort or "(默认)",
        "thinking": "(默认)" if thinking is None else ("enabled" if thinking else "disabled"),
        "model": current_ai_model(),
        "elapsed_s": round(_t.perf_counter() - t0, 1),
        "chunks": n_chunks,
        "reasoning_chars": reasoning_chars,
        "content_chars": content_chars,
        "finish_reason": sorted(finish_reasons),
        "error": err,
        # 正文样本: 让人能判断"质量差别", 不只是看字数
        "content_head": body[:400],
        "content_tail": body[-200:] if len(body) > 600 else "",
    }


def _resolve_data_dir() -> str | None:
    """尽力取 data_dir(供审计): 全局 app 状态 → settings。"""
    try:
        from app.main import app
        return str(app.state.repo.store.data_dir)
    except Exception:
        try:
            from app.config import settings
            return str(getattr(settings, "data_dir", "") or "") or None
        except Exception:
            return None


async def _stream_openai(
    messages: Sequence[Message],
    *,
    temperature: float,
    max_tokens: int,
    timeout: float,
    thinking_off: bool = False,
    purpose: str = "",
    function: str = "",
    data_dir: str | None = None,
) -> AsyncIterator[str]:
    ai_key = secrets_store.get_ai_key()
    if not ai_key:
        raise RuntimeError("AI API Key 未配置, 请在设置页配置")

    # try/finally 而不是 async with: 这是个**生成器**, 消费方可能提前 break/关闭,
    # 那时 finally 仍会在 aclose 时执行, 保证连接池被回收(见 _run_openai_once 的说明)。
    client = _openai_client(ai_key, timeout)
    await _ai_concurrency_sem.acquire()
    import time as _time
    _t0 = _time.perf_counter()
    _pt = _ct = _cache_hit = 0
    _err = ""
    try:
        stream = await client.chat.completions.create(
            model=current_ai_model(),
            messages=list(messages),
            temperature=temperature,
            # 正文预算 → 下发上限(补思考 headroom); 预算≤0 时整个参数不传
            stream=True,


            stream_options={"include_usage": True},
            **token_limit_kwargs(max_tokens, thinking_off=thinking_off),
            **thinking_request_kwargs(thinking_off=thinking_off),
        )


        finish_reasons: set[str] = set()
        n_chunks = 0
        produced = False
        produced_reasoning = False
        async for chunk in stream:
            n_chunks += 1
            _u = getattr(chunk, "usage", None)          # 末尾 usage chunk(可能为 None)
            if _u is not None:
                _pt = int(getattr(_u, "prompt_tokens", 0) or 0)
                _ct = int(getattr(_u, "completion_tokens", 0) or 0)
                _details = getattr(_u, "prompt_tokens_details", None)
                _cache_hit = int(getattr(_details, "cached_tokens", 0) or 0) if _details else 0
                if not _cache_hit:
                    _cache_hit = int(getattr(_u, "prompt_cache_hit_tokens", 0) or 0)
            choice = chunk.choices[0] if chunk.choices else None
            if choice is None:
                continue
            if getattr(choice, "finish_reason", None):
                finish_reasons.add(str(choice.finish_reason))
            delta = choice.delta
            if not delta:
                continue
            if getattr(delta, "reasoning_content", None):
                produced_reasoning = True
            if delta.content:
                produced = True
                yield delta.content
        if not produced:


            if produced_reasoning:
                raise RuntimeError(
                    f"AI 只返回了思考内容、没有正文({n_chunks} 个 chunk, "
                    f"finish_reason={sorted(finish_reasons) or '无'}): 推理模型的正文在 "
                    "delta.content, 思考在 delta.reasoning_content —— 若 finish_reason "
                    "是 length, 多半是 max_tokens 被思考过程吃光, 调大或换非推理模型")
            raise RuntimeError(
                f"AI 未返回任何文本(chat 口径, {n_chunks} 个 chunk, "
                f"finish_reason={sorted(finish_reasons) or '无'}): "
                "可能是模型名不被上游接受或额度/权限问题")
    except Exception as _e:
        _err = str(_e)[:300]
        raise
    finally:
        _ai_concurrency_sem.release()


        try:
            from app.services import ai_audit
            _dd = data_dir or _resolve_data_dir()
            if _dd:
                _no_usage = (_pt == 0 and _ct == 0)
                ai_audit.record(
                    _dd, purpose=purpose or "stream",
                    function=(function or "流式AI") + ("(usage缺失)" if _no_usage else ""),
                    model=current_ai_model(), prompt_tokens=_pt, completion_tokens=_ct,
                    cache_hit_tokens=_cache_hit,
                    duration_ms=int((_time.perf_counter() - _t0) * 1000),
                    ok=not _err, error=_err)
        except Exception:
            pass
        try:
            await client.close()
        except Exception:
            pass


def _responses_input(messages: Sequence[Message]) -> list[Message]:
    """chat 消息 → Responses API 的 input(同为 role/content 结构, 只做净化)。"""
    return [
        {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
        for m in messages
    ]


async def _stream_responses(
    messages: Sequence[Message],
    *,
    temperature: float,
    max_tokens: int,
    timeout: float,
    client=None,
) -> AsyncIterator[str]:
    """走 /v1/responses 并强制流式 —— 该口径的网关不支持非流式。

    只取正文增量(response.output_text.delta), 推理/生命周期等事件忽略。
    """
    # ⚠️所有权: client 由调用方传入时**归调用方关**(_run_openai_once 会关),
    # 只有自己建的才自己关 —— 否则会把调用方还在用的连接池关掉。
    owns_client = client is None
    if owns_client:
        ai_key = secrets_store.get_ai_key()
        if not ai_key:
            raise RuntimeError("AI API Key 未配置, 请在设置页配置")
        client = _openai_client(ai_key, timeout)
        # 并发闸只在**自己拥有** client 时占号: client 由调用方(_run_openai_once)
        # 传入时, 对方已经在自己的出口占了一个号, 这里不占否则一次调用被误记两个
        # 并发槽位, 提前把账号级限流打满。
        await _ai_concurrency_sem.acquire()

    try:
        stream = await client.responses.create(
            model=current_ai_model(),
            input=_responses_input(messages),
            temperature=temperature,


            stream=True,
            **token_limit_kwargs(max_tokens, key="max_output_tokens"),
        )


        seen_types: set[str] = set()
        produced = False
        async for event in stream:
            etype = str(getattr(event, "type", "") or "")
            seen_types.add(etype)
            if etype == "response.output_text.delta":
                delta = getattr(event, "delta", "")
                if delta:
                    produced = True
                    yield delta
        if not produced:
            raise RuntimeError(
                "AI 未返回任何文本(responses 口径): 收到事件 "
                f"{sorted(seen_types) or '无'} —— 若上游网关(如 DeepSeek)不支持 "
                "/v1/responses, 请到设置页把「API 口径」改为 chat")
    finally:
        if owns_client:
            _ai_concurrency_sem.release()
            try:
                await client.close()
            except Exception:
                pass


def _openai_client(api_key: str, timeout: float):
    from openai import AsyncOpenAI

    user_agent = secrets_store.get_ai_config("ai_user_agent", "") or settings.ai_user_agent
    return AsyncOpenAI(
        api_key=api_key,
        base_url=normalize_openai_base_url(secrets_store.get_ai_config("ai_base_url", settings.ai_base_url)),
        timeout=timeout,
        max_retries=2,
        default_headers={"User-Agent": user_agent},
    )


async def _run_codex_cli(
    messages: Sequence[Message],
    *,
    max_tokens: int,
    timeout: float,
) -> str:
    prompt = _codex_prompt(messages, max_tokens=max_tokens)
    with tempfile.TemporaryDirectory(prefix="sniper-codex-run-") as run_dir:
        run_path = Path(run_dir)
        codex_home_path = run_path / "codex-home"
        workspace_path = run_path / "workspace"
        codex_home_path.mkdir()
        workspace_path.mkdir()
        output_path = codex_home_path / "last-message.txt"
        _prepare_codex_home(codex_home_path)

        args = [
            *_codex_base_command(),
            "exec",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--color",
            "never",
            "--output-last-message",
            str(output_path),
        ]
        model = current_ai_model().strip()
        if model:
            args.extend(["--model", model])
        args.extend(["--cd", str(workspace_path), "-"])

        env = os.environ.copy()
        env.setdefault("NO_COLOR", "1")
        env["CODEX_HOME"] = str(codex_home_path)

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(prompt.encode("utf-8")),
                timeout=timeout,
            )
        except TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise RuntimeError("Codex CLI 调用超时, 请稍后重试或检查本机 Codex 登录状态") from exc

        out = _clean_process_text(stdout)
        err = _clean_process_text(stderr)
        final_message = _read_output_file(output_path)
        if proc.returncode != 0:
            detail = err or out or f"exit code {proc.returncode}"
            raise RuntimeError(f"Codex CLI 调用失败: {detail[-1200:]}")
        result = final_message or out
        if not result:
            raise RuntimeError("Codex CLI 未返回内容")
        return result


def _codex_prompt(messages: Sequence[Message], *, max_tokens: int) -> str:
    parts = [
        "You are ZhangTing Sniper's local AI provider.",
        "This is a text-generation task. The working directory is intentionally empty.",
        "Use only the user-provided prompt content below; do not inspect or modify local files.",
        "Return only the final requested content; do not include execution logs.",
    ]
    if max_tokens > 0:
        parts.append(f"Keep the final answer within about {max_tokens} output tokens.")
    for message in messages:
        role = message.get("role", "user")
        content = message.get("content", "")
        parts.append(f"\n<{role}>\n{content}\n</{role}>")
    return "\n".join(parts)


def _codex_base_command() -> list[str]:
    command = current_codex_command()
    resolved = _resolve_command(command)
    if not resolved:
        raise RuntimeError(f"未找到 Codex CLI 命令: {command}")

    if sys.platform == "win32" and resolved.lower().endswith(".ps1"):
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved]
    return [resolved]


def _resolve_command(command: str) -> str | None:
    if command.lower() != CODEX_DEFAULT_COMMAND:
        return None

    if sys.platform == "win32":
        desktop_codex = _resolve_windows_desktop_codex()
        if desktop_codex:
            return desktop_codex

    resolved = shutil.which(command)
    if sys.platform == "win32" and resolved:
        resolved_path = Path(resolved)
        if not resolved_path.suffix:
            cmd_path = resolved_path.with_suffix(".cmd")
            if cmd_path.exists():
                return str(cmd_path)
    if not resolved and sys.platform == "win32" and not command.lower().endswith(".cmd"):
        resolved = shutil.which(f"{command}.cmd")
    if not resolved and sys.platform == "win32":
        resolved = _resolve_windows_codex_command(command)
    return resolved


def _resolve_windows_codex_command(command: str) -> str | None:

    raw = Path(command)
    if raw.parent != Path("."):
        return None

    names = [command]
    if not raw.suffix:
        names = [f"{command}.cmd", f"{command}.exe", f"{command}.bat", f"{command}.ps1", command]

    dirs: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "npm")
    dirs.append(Path.home() / "AppData" / "Roaming" / "npm")

    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(env_name)
        if value:
            dirs.append(Path(value) / "nodejs")

    for directory in dirs:
        for name in names:
            candidate = directory / name
            if candidate.exists():
                return str(candidate)
    return None


def _resolve_windows_desktop_codex() -> str | None:

    local_appdata = os.environ.get("LOCALAPPDATA")
    if not local_appdata:
        return None

    root = Path(local_appdata) / "OpenAI" / "Codex" / "bin"
    if not root.exists():
        return None

    candidates = list(root.glob("*/codex.exe"))
    direct = root / "codex.exe"
    if direct.exists():
        candidates.append(direct)
    if not candidates:
        return None

    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    return str(newest)


def _prepare_codex_home(target: Path) -> None:

    source = _codex_home()
    auth_file = source / "auth.json"
    if auth_file.exists():
        shutil.copy2(auth_file, target / "auth.json")
    _write_compatible_codex_config(target / "config.toml")


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _write_compatible_codex_config(path: Path) -> None:
    config = _read_codex_config()
    lines: list[str] = []

    tier = str(config.get("service_tier") or "").strip()
    if tier not in CODEX_SUPPORTED_SERVICE_TIERS:
        tier = CODEX_SERVICE_TIER_FALLBACK
    lines.append(_toml_string("service_tier", tier))
    lines.append(_toml_string("approval_policy", "never"))
    lines.append(_toml_string("sandbox_mode", "read-only"))

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_codex_config() -> dict:
    path = _codex_home() / "config.toml"
    if not path.exists():
        return {}
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError:
        return _read_codex_config_lenient(path)
    except OSError:
        return {}


def _read_codex_config_lenient(path: Path) -> dict:
    config: dict[str, str] = {}
    pattern = re.compile(r'^\s*([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"\s*$')
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = pattern.match(line)
            if match:
                config[match.group(1)] = match.group(2)
    except OSError:
        pass
    return config


def _toml_string(key: str, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'{key} = "{escaped}"'


def _clean_process_text(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace")
    return _ANSI_RE.sub("", text).strip()


def _read_output_file(path: Path) -> str:
    if path.exists():
        return _ANSI_RE.sub("", path.read_text(encoding="utf-8", errors="replace")).strip()
    return ""
