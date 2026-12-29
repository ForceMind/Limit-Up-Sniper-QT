'能力探测 + CapabilitySet 持久化(§5.3)'
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.config import settings

from .capabilities import Cap, CapabilityLimits, CapabilitySet

logger = logging.getLogger(__name__)

_CAPSET_CACHE_FILE = "capabilities.json"


_CACHE_SCHEMA_VERSION = 5

# 探测用最小代价请求:挑流通性最好的 1 只标的试
_PROBE_SYMBOL = "600000.SH"  # 浦发银行,长期不会退市


def _load_tiers_yaml() -> dict[str, dict[str, dict[str, Any]]]:
    for path in [settings.tiers_yaml, Path("/app/tiers.yaml"), Path("../tiers.yaml")]:
        if path.exists():
            with path.open(encoding="utf-8") as f:
                return yaml.safe_load(f)
    raise FileNotFoundError("tiers.yaml not found")


def _tier_to_capset(tier_def: dict[str, dict[str, Any]]) -> CapabilitySet:
    caps: dict[Cap, CapabilityLimits] = {}
    for cap_name, limits_dict in tier_def.items():
        try:
            cap = Cap(cap_name)
        except ValueError:
            logger.warning("tiers.yaml 存在未知 cap: %s", cap_name)
            continue
        caps[cap] = CapabilityLimits(
            rpm=limits_dict.get("rpm"),
            batch=limits_dict.get("batch"),
            subscribe=limits_dict.get("subscribe"),
        )
    return CapabilitySet(caps)


def _is_transient(e: Exception) -> bool:
    '是否为"可重试的瞬时错误"——网络抖动 / 限流 / 服务端 5xx'
    cls = e.__class__.__name__
    if cls in {
        "RateLimitError", "InternalServerError", "APIError",
        "ConnectionError", "TimeoutError", "ConnectError",
        "ConnectTimeout", "ReadTimeout", "RemoteProtocolError",
        "httpx.ConnectError", "httpx.TimeoutException",
    }:
        return True
    # APIError 体系下,status_code 5xx/429 视为瞬时
    status = getattr(e, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500):
        return True
    return False


def _call_with_retry(fn, attempts: int = 3, backoff: float = 0.6) -> None:
    """调用 fn();对瞬时错误退避重试,权限/参数错误立即抛出。

    attempts=总尝试次数(含首次)。返回 None,异常由调用方分类。
    """
    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            fn()
            return
        except Exception as e:
            last_exc = e
            # 权限/参数类错误:重试无意义,立即抛出交给 try_call 归类
            if not _is_transient(e):
                raise
            # 瞬时错误:最后一轮不再 sleep
            if i < attempts - 1:
                time.sleep(backoff * (i + 1))
    # 重试耗尽,抛出最后一次异常
    assert last_exc is not None
    raise last_exc


def _probe_real(tiers: dict) -> tuple[CapabilitySet, list[str]]:
    """旧上游 SDK 的逐能力探测 — SDK 已移除, 不再可用。

    能力判定统一走 _provider_capset()(provider 声明), 不会到达这里;
    保留符号仅为兼容潜在旧引用。
    """
    raise RuntimeError("旧上游 SDK 探测已移除, 能力由 provider 声明")


def _provider_capset() -> CapabilitySet | None:
    '商业数据源(如必盈): 直接按 provider 声明的能力构建 capset'
    provider_name = (getattr(settings, "data_provider", "") or "").strip().lower()
    # 旧SDK探测已移除: 空或历史遗留值一律按默认商业数据源 biying 处理
    if not provider_name or provider_name == "legacy":
        provider_name = "biying"
    try:
        from app.data_providers.registry import get_provider
        provider = get_provider(provider_name)
        pc = provider.capabilities
    except Exception as e:
        logger.warning("provider capset 构建失败(%s): %s", provider_name, e)
        return None
    lim = CapabilityLimits(rpm=3000, batch=1)   # 必盈: 3000 req/min, 单标的接口
    caps: dict[Cap, CapabilityLimits] = {}
    if getattr(pc, "daily", False):
        caps[Cap.KLINE_DAILY_BY_SYMBOL] = lim
        caps[Cap.KLINE_DAILY_BATCH] = lim
    if getattr(pc, "minute", False):
        caps[Cap.KLINE_MINUTE_BY_SYMBOL] = lim
        caps[Cap.KLINE_MINUTE_BATCH] = lim
        caps[Cap.INTRADAY] = lim
    if getattr(pc, "adj_factor", False):
        caps[Cap.ADJ_FACTOR] = lim
    if getattr(pc, "realtime", False):
        caps[Cap.QUOTE_BY_SYMBOL] = lim
        caps[Cap.QUOTE_BATCH] = lim
        caps[Cap.DEPTH5] = lim            # 必盈 /hsstock/real/five 五档
        caps[Cap.DEPTH5_BATCH] = lim
    if getattr(pc, "financial", False):
        caps[Cap.FINANCIAL] = lim
    return CapabilitySet(caps)


def detect_capabilities(force: bool = False) -> CapabilitySet:
    """探测当前 API Key 的能力集。"""
    # 商业 provider(必盈等): 能力由 provider 声明, 无档位概念
    provider_caps = _provider_capset()
    if provider_caps is not None:
        label = (settings.data_provider or "").strip() or "provider"
        _persist(provider_caps, label,
                 log=[f"数据源 {label}: 能力由 provider 声明(商业API无档位)"],
                 missing=[], extras=[])
        return provider_caps

    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if not force and cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            cached = json.load(f)
        # schema 版本校验:旧缓存或缺版本号 → 过期,丢弃后重新探测
        if cached.get("schema_version") == _CACHE_SCHEMA_VERSION:
            return _capset_from_json(cached)
        logger.info("capabilities 缓存 schema 版本过期(缓存=%s, 当前=%d), 重新探测",
                    cached.get("schema_version"), _CACHE_SCHEMA_VERSION)

    tiers = _load_tiers_yaml()
    # 旧SDK已移除: 到达此处说明 provider 能力构建失败, 按 none 档兜底
    capset = _tier_to_capset(tiers["none"])
    _persist(capset, "None", log=["provider 能力不可用, none 档兜底"], missing=[], extras=[])
    return capset


# ===== Tier 代表性 capability(signature caps)=====
# 拥有**任意一个**即认作该档及以上。自上而下匹配。
# 这套设计的好处:单个 capability 探测的 transient 失败不会把整体档位"误降"。
TIER_SIGNATURES: dict[str, set[Cap]] = {
    "expert":  {Cap.FINANCIAL, Cap.INTRADAY_BATCH, Cap.WEBSOCKET},
    "pro":     {Cap.KLINE_MINUTE_BATCH, Cap.KLINE_MINUTE_BY_SYMBOL,
                Cap.INTRADAY, Cap.DEPTH5, Cap.DEPTH5_BATCH},
    "starter": {Cap.QUOTE_BATCH, Cap.KLINE_DAILY_BATCH,
                Cap.ADJ_FACTOR, Cap.QUOTE_POOL},
    # free / none 不需 signature — 由 _classify_tier 的分水岭逻辑判定
}


@dataclass(slots=True, frozen=True)
class TierClassification:
    '档位判定结果'

    tier: str            # "none" / "free" / "starter" / "pro" / "expert"
    is_invalid: bool     # 无效 key(连单只日K都拿不到)
    is_free: bool        # 免费有效 key(有日K、无复权因子)


def _classify_tier(capset: CapabilitySet, tiers: dict) -> TierClassification:
    '根据探测出的能力集判定档位'
    held = set(capset.all().keys())

    # 1) 连单只日K都没有 → 无效 key
    if Cap.KLINE_DAILY_BY_SYMBOL not in held:
        return TierClassification(tier="none", is_invalid=True, is_free=False)

    # 2) 有日K但无复权因子 → 免费 key
    if Cap.ADJ_FACTOR not in held:
        return TierClassification(tier="free", is_invalid=False, is_free=True)


    if held & TIER_SIGNATURES["expert"]:
        base = "expert"
    elif held & TIER_SIGNATURES["pro"]:
        base = "pro"
    elif held & TIER_SIGNATURES["starter"]:
        base = "starter"
    else:
        # 有复权因子但无任何代表能力 — 兜底为 starter(复权本身是 starter 特征)
        base = "starter"
    return TierClassification(tier=base, is_invalid=False, is_free=False)

# 补丁友好命名(label 后缀用)
_CAP_ALIASES: dict[Cap, str] = {
    Cap.KLINE_MINUTE_BATCH: "分钟K",
    Cap.KLINE_MINUTE_BY_SYMBOL: "分钟K",
    Cap.INTRADAY: "分时",
    Cap.INTRADAY_BATCH: "批量分时",
    Cap.DEPTH5: "五档",
    Cap.DEPTH5_BATCH: "批量五档",
    Cap.WEBSOCKET: "WS",
    Cap.FINANCIAL: "财务",
    Cap.ADJ_FACTOR: "复权",
    Cap.QUOTE_BATCH: "批量行情",
    Cap.QUOTE_POOL: "标的池",
    Cap.KLINE_DAILY_BATCH: "日K批量",
}


def _override_limits_with_detected_tier(
    capset: CapabilitySet, label: str, tiers: dict,
) -> CapabilitySet:
    '探测完成后,用判档对应的 limits 覆盖每个 cap 的速率/批量'
    base_name = label.split()[0].split("+")[0].strip().lower()  # "Pro + 分钟K" → "pro"
    tier_limits = tiers.get(base_name, {})
    new_caps: dict[Cap, CapabilityLimits] = {}
    for cap, _old_lim in capset.all().items():
        spec = tier_limits.get(cap.value)
        if spec:
            new_caps[cap] = CapabilityLimits(
                rpm=spec.get("rpm"),
                batch=spec.get("batch"),
                subscribe=spec.get("subscribe"),
            )
        else:
            # 不在该档定义里(extras),用 expert 档兜底(最宽松)
            expert_spec = tiers.get("expert", {}).get(cap.value, {})
            new_caps[cap] = CapabilityLimits(
                rpm=expert_spec.get("rpm"),
                batch=expert_spec.get("batch"),
                subscribe=expert_spec.get("subscribe"),
            )
    return CapabilitySet(new_caps)


def _tier_caps_set(tiers: dict, tier_name: str) -> set[Cap]:
    """读 tiers.yaml 的某档定义,转为 Cap 集合。"""
    return {Cap(c) for c in tiers.get(tier_name, {}).keys() if c in {x.value for x in Cap}}


def _compute_label_and_missing(
    capset: CapabilitySet, tiers: dict,
) -> tuple[str, list[str], list[str]]:
    '返回 (label, missing_caps, extra_caps)'
    held = set(capset.all().keys())

    # 1) 完全匹配 — 干净命中某档
    for tier_name in ["free", "starter", "pro", "expert"]:
        if held == _tier_caps_set(tiers, tier_name):
            return tier_name.capitalize(), [], []

    # 2) 按 signature 自上而下判档
    if held & TIER_SIGNATURES["expert"]:
        base = "expert"
    elif held & TIER_SIGNATURES["pro"]:
        base = "pro"
    elif held & TIER_SIGNATURES["starter"]:
        base = "starter"
    else:
        base = "free"

    base_caps = _tier_caps_set(tiers, base)
    missing = sorted(c.value for c in (base_caps - held))
    extras = (base_caps and (held - base_caps)) or set()  # extras 是超出该档的部分

    # 实际超出 = held 中"既不属于本档、也不属于本档下方任何档"的 cap
    # 简化:extras = held - base_caps
    extras_set = held - base_caps

    # 3) 拼 label
    if not extras_set:
        # 完全在本档内(可能缺一两项 — 由 missing 反映)
        return base.capitalize(), missing, []

    # 补丁过多 → 用 "≈" 形式
    if len(extras_set) > 3:
        return f"{base.capitalize()}+", missing, sorted(c.value for c in extras_set)

    suffix = sorted({_CAP_ALIASES.get(e, str(e)) for e in extras_set})
    return f"{base.capitalize()} + " + " + ".join(suffix), missing, sorted(c.value for c in extras_set)


def _compute_label(capset: CapabilitySet, tiers: dict) -> str:
    """对外简化签名 — 只要 label。"""
    label, _missing, _extras = _compute_label_and_missing(capset, tiers)
    return label


def _persist(
    capset: CapabilitySet,
    label: str,
    log: list[str] | None = None,
    missing: list[str] | None = None,
    extras: list[str] | None = None,
    invalid_key: bool = False,
) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    payload = {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "label": label,
        "capabilities": capset.to_dict(),
        "probe_log": log or [],
        "missing_caps": missing or [],   # 本档应有但未探测到
        "extras_caps": extras or [],     # 超出本档的额外能力
        "invalid_key": invalid_key,      # 探测出的 key 无效(连单只日K都拿不到)
    }
    with cache_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _capset_from_json(data: dict[str, Any]) -> CapabilitySet:
    caps: dict[Cap, CapabilityLimits] = {}
    for cap_name, lim in data.get("capabilities", {}).items():
        try:
            cap = Cap(cap_name)
        except ValueError:
            continue
        caps[cap] = CapabilityLimits(
            rpm=lim.get("rpm"),
            batch=lim.get("batch"),
            subscribe=lim.get("subscribe"),
        )
    return CapabilitySet(caps)


def tier_label() -> str:
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            return json.load(f).get("label", "Unknown")
    return "Unknown"


def probe_log() -> list[str]:
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            return json.load(f).get("probe_log", [])
    return []


def missing_caps() -> list[str]:
    """本档应有但未探测到的 capability — 通常意味着探测有 bug 或权限边界。"""
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            return json.load(f).get("missing_caps", [])
    return []


def extras_caps() -> list[str]:
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            return json.load(f).get("extras_caps", [])
    return []


def is_invalid_key() -> bool:
    """最近一次探测是否判定 key 无效(连单只日K都拿不到)。

    settings 层据此清除已存的 key,避免乱填的 key 被持久化。
    """
    cache_path = settings.data_dir / _CAPSET_CACHE_FILE
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            return bool(json.load(f).get("invalid_key", False))
    return False


def base_tier_name() -> str:
    '当前档位的基础名(小写): none / free / starter / pro / expert'
    label = tier_label()
    return label.split()[0].split("+")[0].strip().lower()
