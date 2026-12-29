'AI 调用审计'
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

logger = logging.getLogger(__name__)


_CN_TZ = timezone(timedelta(hours=8))


def _to_cn(ts: str) -> str:
    """带时区的 ISO 时间归一到北京时间(历史记录是 UTC 写的, 不转会新旧差8小时并存)。"""
    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    return ts if dt.tzinfo is None else dt.astimezone(_CN_TZ).isoformat(timespec="seconds")

_lock = Lock()


_DEFAULT_PRICE = {
    "off": {"in": 1.0, "out": 4.0, "cache_in": 0.02},
    "peak": {"in": 2.0, "out": 8.0, "cache_in": 0.04},
}


def _normalize_price(val: dict) -> dict:
    """任意写法 → {"off": {...}, "peak": {...}}。缺档位/缺字段按默认补齐。"""
    if not isinstance(val, dict):
        return {k: dict(v) for k, v in _DEFAULT_PRICE.items()}
    if "off" in val or "peak" in val:
        out = {}
        for tier in ("off", "peak"):
            src = val.get(tier) or val.get("off") or val.get("peak") or {}
            d = _DEFAULT_PRICE[tier]
            _in = float(src.get("in", d["in"]))
            out[tier] = {"in": _in,
                         "out": float(src.get("out", d["out"])),
                         # cache_in 缺省取未命中价的 1/10(DeepSeek 的历史比例),
                         # **不是**丢掉不算 —— 丢掉会让缓存命中按满价计, 花费虚高。
                         "cache_in": float(src.get("cache_in", _in * 0.1))}
        return out
    _in = float(val.get("in", _DEFAULT_PRICE["off"]["in"]))
    flat = {"in": _in, "out": float(val.get("out", _DEFAULT_PRICE["off"]["out"])),
            "cache_in": float(val.get("cache_in", _in * 0.1))}
    return {"off": dict(flat), "peak": dict(flat)}   # 扁平 = 不分峰谷


def _audit_dir(data_dir) -> Path:
    p = Path(data_dir) / "ai_audit"
    p.mkdir(parents=True, exist_ok=True)
    return p


def price_for_tier(data_dir, model: str, tier: str) -> dict:
    '按**指定档位**取单价(供预算闸从 token 重算历史花费)'
    key = "off" if tier not in ("peak", "off") else tier
    try:
        pf = _audit_dir(data_dir) / "pricing.json"
        if pf.exists():
            table = json.loads(pf.read_text(encoding="utf-8"))
            for k, val in table.items():
                if k and k in model:
                    return _normalize_price(val)[key]
    except Exception:
        pass
    return dict(_DEFAULT_PRICE[key])


def _price_for(data_dir, model: str, at=None) -> dict:
    '该模型在 `at` 时刻(缺省=现在)适用的单价 {in, out, cache_in}'
    from app.services import ai_peak
    # "flat"(峰谷开关关闭)取基准档 —— 与"恰好落在空闲时段"同价, 但审计里分得清
    tier = ai_peak.tier(at)
    price_key = "off" if tier == "flat" else tier
    try:
        pf = _audit_dir(data_dir) / "pricing.json"
        if pf.exists():
            table = json.loads(pf.read_text(encoding="utf-8"))
            for key, val in table.items():
                if key and key in model:
                    return _normalize_price(val)[price_key]
    except Exception:
        pass
    return dict(_DEFAULT_PRICE[price_key])


def get_pricing(data_dir) -> dict:

    pf = _audit_dir(data_dir) / "pricing.json"
    table = {}
    if pf.exists():
        try:
            table = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            table = {}
    return {"default": dict(_DEFAULT_PRICE), "models": table, "unit": "元/百万token"}


def set_pricing(data_dir, models: dict) -> dict:
    """设置模型计价表。models={"deepseek-chat": {"in": 2.0, "out": 8.0}, ...}"""
    from app.services.atomic_io import atomic_write_text
    clean: dict = {}
    for k, v in (models or {}).items():
        key = str(k).strip()
        if not key or not isinstance(v, dict):
            continue
        try:
            # ⚠️ 旧实现只保留 in/out —— 用设置页改一次价, **cache_in 就被丢掉**,
            # 之后缓存命中按未命中价的 1/10 兜底(碰巧接近)或按满价算, 账单失真。
            # 现在整条(含峰谷两档)规范化后原样存, 一个字段都不丢。
            clean[key] = _normalize_price(v)
        except (TypeError, ValueError):
            continue
    atomic_write_text(_audit_dir(data_dir) / "pricing.json",
                      json.dumps(clean, ensure_ascii=False, indent=2))
    return get_pricing(data_dir)


def record(
    data_dir,
    *,
    purpose: str,
    function: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    duration_ms: int,
    cache_hit_tokens: int = 0,
    cache_miss_tokens: int = 0,
    request_summary: str = "",
    response_summary: str = "",
    ok: bool = True,
    error: str = "",
) -> None:
    """写一条 AI 调用审计记录(容错: 审计失败绝不影响主流程)。"""
    try:
        from app.services.ai_peak import tier as _tier
        _now = datetime.now(_CN_TZ)
        price = _price_for(data_dir, model or "", at=_now)


        hit = max(0, int(cache_hit_tokens or 0))
        miss = max(0, int(prompt_tokens or 0) - hit)
        cost = (miss / 1_000_000 * price["in"]
                + hit / 1_000_000 * price.get("cache_in", price["in"] * 0.1)
                + completion_tokens / 1_000_000 * price["out"])
        rec = {
            "ts": _now.isoformat(timespec="seconds"),
            # 计价档位落盘: 事后对账时才分得清"这条为什么贵一倍"(高峰 vs 空闲)
            "price_tier": _tier(_now),
            "purpose": purpose or "",
            "function": function or "",
            "model": model or "",
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "total_tokens": int((prompt_tokens or 0) + (completion_tokens or 0)),
            "cache_hit_tokens": hit,
            "cache_miss_tokens": miss,
            # ⚠️ 8 位小数: V4 Flash 缓存命中价 0.05元/百万 = 5e-8 元/token,
            # 5 位小数会把"每次几百 token 的小调用"整个抹成 0(累加起来就漏账)。
            "cost_cny": round(cost, 8),
            "duration_ms": int(duration_ms or 0),
            "request": (request_summary or "")[:500],
            "response": (response_summary or "")[:500],
            "ok": bool(ok),
            "error": (error or "")[:300],
        }
        month = rec["ts"][:7]
        path = _audit_dir(data_dir) / f"{month}.jsonl"
        with _lock, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        # 让日额度闸立刻看见这次消费 —— 不失效的话 5 秒缓存窗口内的并发调用
        # 会拿着旧数字一起冲过闸(限流器的经典漏洞)。
        try:
            from app.services import ai_budget
            ai_budget.invalidate()
        except Exception:
            pass
    except Exception as e:
        logger.warning("ai_audit 记录写入失败: %s", e)


def read(data_dir, *, limit: int = 50, offset: int = 0,
         purpose: str = "", function: str = "", month: str = "") -> dict:
    '分页读取审计记录(最新在前)+ 汇总(总调用/总token/总花费)'
    d = _audit_dir(data_dir)
    files = sorted(d.glob("*.jsonl"), reverse=True)
    if month:
        files = [f for f in files if f.stem == month]
    rows: list[dict] = []
    read_errors: list[str] = []
    for f in files:
        try:
            for ln in reversed(f.read_text(encoding="utf-8").strip().splitlines()):
                try:
                    _r = json.loads(ln)
                except Exception:
                    continue
                _r["ts"] = _to_cn(str(_r.get("ts", "")))   # 历史 UTC 记录归一到北京时间
                rows.append(_r)
        except Exception as e:
            read_errors.append(f"{f.name}: {e}")
            continue
    if purpose:
        rows = [r for r in rows if purpose in str(r.get("purpose", ""))]
    if function:
        rows = [r for r in rows if function in str(r.get("function", ""))]
    total = len(rows)
    agg_tokens = sum(int(r.get("total_tokens", 0)) for r in rows)
    agg_cost = round(sum(float(r.get("cost_cny", 0)) for r in rows), 4)
    page = rows[offset: offset + limit]
    months = sorted({f.stem for f in d.glob("*.jsonl")}, reverse=True)
    # DeepSeek 前缀缓存命中率: 优化有没有生效只能看这个数, 不能靠猜。
    # 老记录没有这两个字段(缺省 0), 所以刚上线时命中率会偏低 —— 那是历史数据的
    # 口径差, 不是缓存没工作, 别据此下结论。
    agg_hit = sum(int(r.get("cache_hit_tokens", 0) or 0) for r in rows)
    agg_prompt = sum(int(r.get("prompt_tokens", 0) or 0) for r in rows)
    return {"items": page, "total": total, "sum_tokens": agg_tokens,
            "sum_cost_cny": agg_cost, "months": months,
            "cache_hit_tokens": agg_hit, "prompt_tokens": agg_prompt,
            "cache_hit_rate": round(agg_hit / agg_prompt, 4) if agg_prompt else None,
            "read_errors": read_errors}


class Timer:
    """with 块计时, 供调用方记录 duration_ms。"""

    def __enter__(self):
        self._t = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.ms = int((time.perf_counter() - self._t) * 1000)
        return False
