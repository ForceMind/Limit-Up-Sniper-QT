from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict = {"cfg": None, "mtime": 0.0}

# 板块代码前缀(单一真源; is_a_share 等判定都由此派生)
BOARD_PREFIXES: dict[str, tuple[str, ...]] = {
    "sh_main": ("600", "601", "603", "605"),
    "sz_main": ("000", "001", "002", "003"),
    "gem": ("300", "301"),                       # 创业板
    "star": ("688", "689"),                      # 科创板
    "bse": ("430", "830", "831", "832", "833", "834", "835", "836", "837",
            "838", "839", "870", "871", "872", "873", "874", "920"),   # 北交所
}


ETF_PREFIXES = ("510", "511", "512", "513", "515", "516", "517", "518", "588",
                "159", "560", "561", "562", "563")
FUND_BOND_PREFIXES = ("150", "151", "110", "113", "118", "127", "128", "123")


DEFAULT: dict = {
    "version": 1,
    "monitor": {
        "boards": {"sh_main": True, "sz_main": True, "gem": True,
                   "star": True, "bse": True},
        "asset_types": {"stock": True, "etf": False, "fund": False, "bond": False},
    },
    "tradable": {
        "boards": {"sh_main": True, "sz_main": True, "gem": True,
                   "star": False, "bse": False},     # NN现状: 无科创(白名单例外)/无北交所
        # 非股票资产可否买入。默认全 False = 原 in_tradable "非股票一律不可交易" 的行为,
        # 只是从写死改成可配置(要让模型买ETF, 须同时开 monitor.etf 与 tradable.etf)。
        "asset_types": {"stock": True, "etf": False, "fund": False, "bond": False},
        "whitelist_star_kc50": True,                 # 科创50成分放行(现状)
        "capital_gates": {"gem_min_capital": 200_000, "star_min_capital": 500_000},
        "intraday_max_float_mktcap": 8e10,
    },
}

# 放宽方向: 数值门槛调低=放宽的键 / 调高=放宽的键(用于 _widened 二次确认判定)
_LOWER_IS_WIDER = ("gem_min_capital", "star_min_capital")
_HIGHER_IS_WIDER = ("intraday_max_float_mktcap",)


def _path(data_dir) -> Path:
    return Path(data_dir) / "universe.json"


def _deepcopy(cfg: dict) -> dict:
    return json.loads(json.dumps(cfg))


def load(data_dir=None) -> dict:
    '当前配置(带默认兜底+文件mtime缓存)'
    if data_dir is None:
        return _deepcopy(DEFAULT)
    p = _path(data_dir)
    try:
        mt = p.stat().st_mtime if p.exists() else 0.0
    except OSError:
        mt = 0.0
    with _lock:
        if _cache["cfg"] is not None and _cache["mtime"] == mt:
            return _deepcopy(_cache["cfg"])
    cfg = _deepcopy(DEFAULT)
    if p.exists():
        try:
            user = json.loads(p.read_text(encoding="utf-8"))
            for layer in ("monitor", "tradable"):
                if isinstance(user.get(layer), dict):
                    cfg[layer].update({k: v for k, v in user[layer].items()
                                       if k in cfg[layer] or k in (
                                           "whitelist_star_kc50", "capital_gates",
                                           "intraday_max_float_mktcap")})
            for k in ("version", "updated_at", "updated_by"):
                if k in user:
                    cfg[k] = user[k]
        except Exception as e:
            logger.error("universe.json 损坏, 回落默认口径(fail-safe): %s", e)
    with _lock:
        _cache["cfg"] = cfg
        _cache["mtime"] = mt
    return _deepcopy(cfg)   # 缓存里那份只归本模块所有, 交出去的永远是副本


def _code6(symbol: str) -> str:

    s = str(symbol)
    for part in (s.split(".")[-1], s.split(".")[0]):
        p6 = part[:6]
        if len(p6) == 6 and p6.isdigit():
            return p6
    return ""


def board_of(symbol: str) -> str | None:
    """代码→板块键(非股票返回 None)。"""
    code = _code6(symbol)
    if not code:
        return None
    for board, prefixes in BOARD_PREFIXES.items():
        if code.startswith(prefixes):
            return board
    return None


def asset_type_of(symbol: str) -> str:
    """代码→资产类型: stock/etf/fund/bond/unknown。"""
    code = _code6(symbol)
    if board_of(symbol):
        return "stock"
    if code.startswith(ETF_PREFIXES):
        return "etf"
    if code.startswith(FUND_BOND_PREFIXES):
        return "fund" if code.startswith(("150", "151")) else "bond"
    return "unknown"


def in_monitor(symbol: str, cfg: dict | None = None, data_dir=None) -> bool:
    """是否在监控范围(平台看的口径: 行情统计/看板/六榜/日线同步)。"""
    c = cfg or load(data_dir)
    at = asset_type_of(symbol)
    if not c["monitor"]["asset_types"].get(at, False):
        return False
    if at == "stock":
        b = board_of(symbol)
        return bool(b and c["monitor"]["boards"].get(b, False))
    return True


_BOARD_CN = {"sh_main": "沪市主板", "sz_main": "深市主板", "gem": "创业板",
             "star": "科创板", "bse": "北交所"}
_ASSET_CN = {"stock": "股票", "etf": "ETF", "fund": "基金", "bond": "债券",
             "unknown": "未知品种"}


def tradable_reason(symbol: str, cfg: dict | None = None, data_dir=None, *,
                    capital: float | None = None,
                    kc50: set[str] | None = None) -> tuple[bool, str]:
    """可交易判定 + **拒绝原因**(供下单拒单流水/前端提示)。返回 (ok, reason)。

    reason 在 ok=True 时为空串。这是 in_tradable 的实现体, 两者永远同结论。
    """
    c = cfg or load(data_dir)
    at = asset_type_of(symbol)
    if not in_monitor(symbol, c):
        return False, f"不在监控范围({_ASSET_CN.get(at, at)})"
    b = board_of(symbol)
    if not b:
        # 非股票(ETF/基金/债): 由 tradable.asset_types 决定, 默认全关(= 迁移前写死的行为)
        if c["tradable"].get("asset_types", {}).get(at, False):
            return True, ""
        return False, f"{_ASSET_CN.get(at, at)}不在可交易范围"
    if not c["tradable"].get("asset_types", {}).get("stock", True):
        return False, "股票不在可交易范围"
    code = _code6(symbol)
    allowed = c["tradable"]["boards"].get(b, False)
    if not allowed and b == "star" and c["tradable"].get("whitelist_star_kc50"):
        allowed = bool(kc50 and code in kc50)      # 科创板白名单例外
    if not allowed:
        return False, f"{_BOARD_CN.get(b, b)}不在可交易范围"
    if capital is not None:
        gates = c["tradable"].get("capital_gates") or {}
        for board_key, gate_key in (("gem", "gem_min_capital"), ("star", "star_min_capital")):
            if b == board_key:
                need = float(gates.get(gate_key, 0))
                if capital < need:
                    return False, f"{_BOARD_CN[b]}需资金≥{need:,.0f}(当前{capital:,.0f})"
    return True, ""


def in_tradable(symbol: str, cfg: dict | None = None, data_dir=None, *,
                capital: float | None = None, kc50: set[str] | None = None) -> bool:
    '是否可交易(模型买的口径)'
    return tradable_reason(symbol, cfg, data_dir, capital=capital, kc50=kc50)[0]


def admission(data_dir, capital: float | None = None):
    '构造买单准入闭包'
    cache: dict = {}

    def _check(symbol: str) -> tuple[bool, str]:
        kc50 = cache.get("kc50")
        if kc50 is None:
            try:
                from app.services.bar_nn_server import load_kc50
                kc50 = load_kc50(data_dir)
                cache["kc50"] = kc50          # 只在**成功**时缓存
            except Exception as e:


                logger.debug("科创50成分加载失败, 本次白名单不生效(不缓存): %s", e)
                kc50 = set()
        return tradable_reason(symbol, data_dir=data_dir, capital=capital, kc50=kc50)

    return _check


def validate(cfg: dict) -> list[str]:
    """校验配置。返回问题列表(空=通过)。核心: tradable ⊆ monitor。"""
    errs = []
    for b, on in (cfg.get("tradable", {}).get("boards") or {}).items():
        if on and not (cfg.get("monitor", {}).get("boards") or {}).get(b, False):
            errs.append(f"可交易板块 {b} 不在监控范围内(tradable 必须 ⊆ monitor)")
    for a, on in (cfg.get("tradable", {}).get("asset_types") or {}).items():
        if on and not (cfg.get("monitor", {}).get("asset_types") or {}).get(a, False):
            errs.append(f"可交易品种 {a} 不在监控范围内(tradable 必须 ⊆ monitor)")
    if (cfg.get("tradable", {}).get("whitelist_star_kc50")
            and not (cfg.get("monitor", {}).get("boards") or {}).get("star", False)):
        errs.append("科创50白名单开启但监控范围未含科创板")
    if not (cfg.get("monitor", {}).get("asset_types") or {}).get("stock", False):
        errs.append("监控范围必须含股票(stock)")
    return errs


def _widened(old: dict, new: dict) -> list[str]:
    '列出被放宽的项(需二次确认)'
    out = []
    for layer in ("monitor", "tradable"):
        for key in ("boards", "asset_types"):
            o = (old.get(layer, {}).get(key) or {})
            n = (new.get(layer, {}).get(key) or {})
            for k, v in n.items():
                if v and not o.get(k, False):
                    out.append(f"{layer}.{key}.{k}")
    o_t, n_t = old.get("tradable", {}) or {}, new.get("tradable", {}) or {}
    if n_t.get("whitelist_star_kc50") and not o_t.get("whitelist_star_kc50"):
        out.append("tradable.whitelist_star_kc50")
    o_g, n_g = (o_t.get("capital_gates") or {}), (n_t.get("capital_gates") or {})
    for k in _LOWER_IS_WIDER:
        if k in n_g and float(n_g[k]) < float(o_g.get(k, n_g[k])):
            out.append(f"tradable.capital_gates.{k}")
    for k in _HIGHER_IS_WIDER:              # 上限调高 = 更多标的进范围 = 放宽
        if k in n_t and float(n_t[k]) > float(o_t.get(k, n_t[k])):
            out.append(f"tradable.{k}")
    return out


def save(data_dir, cfg: dict, *, actor: str = "", confirm: bool = False) -> dict:
    """保存配置。收窄即时生效; **放宽需 confirm=True**。返回 {status,...}。"""
    from app.services.atomic_io import atomic_write_text
    errs = validate(cfg)
    if errs:
        return {"status": "invalid", "errors": errs}
    old = load(data_dir)
    widened = _widened(old, cfg)
    if widened and not confirm:
        return {"status": "need_confirm", "widened": widened,
                "note": "放宽范围需二次确认(confirm=true)"}
    out = json.loads(json.dumps(cfg))
    out["version"] = int(old.get("version", 1)) + 1
    out["updated_at"] = datetime.now().isoformat(timespec="seconds")
    out["updated_by"] = actor or "unknown"
    atomic_write_text(_path(data_dir), json.dumps(out, ensure_ascii=False, indent=2))
    with _lock:                              # 失效缓存
        _cache["cfg"] = None
        _cache["mtime"] = 0.0
    try:                                     # 审计流水
        rec = {"ts": out["updated_at"], "by": out["updated_by"],
               "version": out["version"], "widened": widened}
        with (Path(data_dir) / "universe_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.debug("范围审计写入失败: %s", e)
    logger.warning("标的范围已更新(v%d, by=%s)%s", out["version"], out["updated_by"],
                   (", 放宽: " + ",".join(widened)) if widened else "")
    return {"status": "ok", "version": out["version"], "widened": widened}


def audit_log(data_dir, limit: int = 20) -> list[dict]:
    p = Path(data_dir) / "universe_audit.jsonl"
    if not p.exists():
        return []
    try:
        lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except Exception:
        return []
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return list(reversed(out))
