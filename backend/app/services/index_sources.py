'指数行情多源兜底'
from __future__ import annotations

import json
import logging
import math
import urllib.parse

import polars as pl

from app.data_providers import http_client

logger = logging.getLogger(__name__)

# 核心指数白名单: 必盈后缀码 → (中文名, 腾讯/新浪前缀码, 东财secid)
INDEX_MAP: dict[str, tuple[str, str, str]] = {
    "000001.SH": ("上证指数", "sh000001", "1.000001"),
    "399001.SZ": ("深证成指", "sz399001", "0.399001"),
    "399006.SZ": ("创业板指", "sz399006", "0.399006"),
    "000680.SH": ("科创综指", "sh000680", "1.000680"),
    "000688.SH": ("科创50", "sh000688", "1.000688"),
    "000300.SH": ("沪深300", "sh000300", "1.000300"),
    "000905.SH": ("中证500", "sh000905", "1.000905"),
    "000016.SH": ("上证50", "sh000016", "1.000016"),
    "000852.SH": ("中证1000", "sh000852", "1.000852"),
}


def _get(url: str, timeout: int = 8, gbk: bool = False) -> str:

    host = urllib.parse.urlsplit(url).hostname or "index_fallback"
    src = http_client.get_source(f"index:{host}", rpm=600, headers={
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://finance.sina.com.cn",
    })
    return src.get_text(url, timeout=timeout, encoding="gbk" if gbk else "utf-8")


def _biying_lic() -> str:
    from app.services.index_sync import _biying_lic as _l
    return _l()


# ---------------------------------------------------------------------------
# 实时行情
# ---------------------------------------------------------------------------

def _rt_biying(syms: list[str]) -> list[dict]:
    # biying 层走 provider 中间层(不再拼裸URL); 腾讯/新浪/东财兜底仍是有意的替代源。
    from app.config import settings as _settings
    from app.data_providers.registry import get_provider
    _prov = get_provider(getattr(_settings, "data_provider", "biying"))
    if not hasattr(_prov, "get_index_realtime"):
        return []
    out = []
    for r in _prov.get_index_realtime(syms):
        sym = r.get("symbol")
        if sym in INDEX_MAP:
            r["name"] = INDEX_MAP[sym][0]
        out.append(r)
    return out


def _rt_tencent(syms: list[str]) -> list[dict]:

    codes = ",".join(INDEX_MAP[s][1] for s in syms)
    try:
        raw = _get(f"https://qt.gtimg.cn/q={codes}", 8, gbk=True)
    except Exception:
        return []
    out = []
    for line in raw.strip().split("\n"):
        if "=" not in line:
            continue
        body = line.split('="', 1)[1].rstrip('";') if '="' in line else ""
        f = body.split("~")
        if len(f) < 6:
            continue
        code = f[2]
        sym = next((s for s in syms if INDEX_MAP[s][1].endswith(code)), None)
        if not sym:
            continue
        try:
            last = float(f[3]); prev = float(f[4]); opn = float(f[5])
            pct = (last / prev - 1) * 100 if prev else 0.0
            out.append({
                "symbol": sym, "name": INDEX_MAP[sym][0],
                "last_price": last, "change_pct": round(pct, 4),
                "open": opn, "high": float(f[33]) if len(f) > 33 else None,
                "low": float(f[34]) if len(f) > 34 else None, "prev_close": prev,
                "amount": None, "volume": float(f[6]) if f[6] else None,
            })
        except (ValueError, IndexError):
            continue
    return out


def _rt_sina(syms: list[str]) -> list[dict]:

    codes = ",".join(INDEX_MAP[s][1] for s in syms)
    try:
        raw = _get(f"https://hq.sinajs.cn/list={codes}", 8, gbk=True)
    except Exception:
        return []
    out = []
    for line in raw.strip().split("\n"):
        if '="' not in line:
            continue
        head, body = line.split('="', 1)
        code = head.split("hq_str_")[-1][2:]
        sym = next((s for s in syms if INDEX_MAP[s][1].endswith(code)), None)
        if not sym:
            continue
        f = body.rstrip('";').split(",")
        # 新浪指数: [名, 今开, 昨收, 现价, 最高, 最低, ...]
        if len(f) < 6:
            continue
        try:
            opn = float(f[1]); prev = float(f[2]); last = float(f[3])
            pct = (last / prev - 1) * 100 if prev else 0.0
            out.append({
                "symbol": sym, "name": INDEX_MAP[sym][0],
                "last_price": last, "change_pct": round(pct, 4),
                "open": opn, "high": float(f[4]), "low": float(f[5]),
                "prev_close": prev, "amount": None, "volume": None,
            })
        except (ValueError, IndexError):
            continue
    return out


def _rt_eastmoney(syms: list[str]) -> list[dict]:

    out = []
    for sym in syms:
        secid = INDEX_MAP[sym][2]
        try:
            d = json.loads(_get(
                f"https://push2.eastmoney.com/api/qt/stock/get?secid={secid}"
                f"&fields=f43,f60,f46,f44,f45,f169,f170", 6))
        except Exception:
            continue
        data = (d or {}).get("data") or {}
        if not data.get("f43"):
            continue
        try:
            last = data["f43"] / 100.0
            prev = data.get("f60", 0) / 100.0
            out.append({
                "symbol": sym, "name": INDEX_MAP[sym][0],
                "last_price": last, "change_pct": data.get("f170", 0) / 100.0,
                "open": data.get("f46", 0) / 100.0 or None,
                "high": data.get("f44", 0) / 100.0 or None,
                "low": data.get("f45", 0) / 100.0 or None,
                "prev_close": prev or None, "amount": None, "volume": None,
            })
        except (KeyError, TypeError):
            continue
    return out


def index_realtime(syms: list[str] | None = None) -> tuple[list[dict], str]:
    """核心指数实时行情, 多源自动降级。返回 (rows, source_name)。"""
    syms = [s for s in (syms or list(INDEX_MAP)) if s in INDEX_MAP]
    for name, fn in (("biying", _rt_biying), ("tencent", _rt_tencent),
                     ("sina", _rt_sina), ("eastmoney", _rt_eastmoney)):
        try:
            rows = fn(syms)
        except Exception as e:
            logger.debug("指数实时源 %s 异常: %s", name, e)
            rows = []
        # 至少覆盖半数白名单才算成功, 否则降级
        if len(rows) >= max(1, len(syms) // 2):
            order = {s: i for i, s in enumerate(INDEX_MAP)}
            rows.sort(key=lambda r: order.get(r["symbol"], 99))
            return rows, name
    return [], "none"


# ---------------------------------------------------------------------------
# 历史日K
# ---------------------------------------------------------------------------

def _hist_biying(sym: str, st: str, et: str) -> list[dict]:
    lic = _biying_lic()
    if not lic:
        return []
    try:
        rows = json.loads(_get(
            f"https://api.biyingapi.com/hsindex/history/{sym}/d/{lic}?st={st}&et={et}", 20))
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    return [{"symbol": sym, "date": str(x.get("t"))[:10], "open": x.get("o"),
             "high": x.get("h"), "low": x.get("l"), "close": x.get("c"),
             "volume": x.get("v"), "amount": x.get("a")}
            for x in rows if isinstance(x, dict) and x.get("t")]


def _hist_tencent(sym: str, count: int) -> list[dict]:
    tx = INDEX_MAP[sym][1]
    try:
        d = json.loads(_get(
            f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={tx},day,,,{count},qfq", 15))
    except Exception:
        return []
    node = (d.get("data") or {}).get(tx) or {}
    rows = node.get("day") or node.get("qfqday") or []
    out = []
    for r in rows:  # [date, open, close, high, low, volume]
        if isinstance(r, list) and len(r) >= 6:
            out.append({"symbol": sym, "date": r[0], "open": float(r[1]),
                        "close": float(r[2]), "high": float(r[3]), "low": float(r[4]),
                        "volume": float(r[5]), "amount": None})
    return out


def index_history(syms: list[str], days: int = 400) -> tuple[pl.DataFrame, str]:
    """核心指数历史日K, 必盈→腾讯降级。返回 (df, source_name)。"""
    from datetime import datetime, timedelta
    syms = [s for s in syms if s in INDEX_MAP]
    end = datetime.now()
    start = end - timedelta(days=min(max(days, 30), 1500))
    st, et = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    count = min(max(days, 30), 1500)

    for name, getter in (
        ("biying", lambda s: _hist_biying(s, st, et)),
        ("tencent", lambda s: _hist_tencent(s, count)),
    ):
        frames = []
        for sym in syms:
            recs = getter(sym)
            if recs:
                frames.append(pl.DataFrame(recs).with_columns(
                    pl.col("date").str.to_date("%Y-%m-%d")))
        if frames:
            return pl.concat(frames, how="diagonal_relaxed"), name
    return pl.DataFrame(), "none"


# ---------------------------------------------------------------------------
# 个股实时行情多源兜底(盘中自动交易命脉: 必盈挂了也要拿到价)
# ---------------------------------------------------------------------------

def _tx_prefix(code: str) -> str:
    """6位裸码 → 腾讯/新浪前缀码(sh/sz/bj)。"""
    c = str(code).split(".")[0].zfill(6)
    if c.startswith("6"):
        return "sh" + c
    if c[0] in ("8", "4", "9"):
        return "bj" + c
    return "sz" + c


def _fld(f: list[str], i: int) -> float | None:
    '按下标取一个数值字段'
    if i >= len(f):
        return None
    s = (f[i] or "").strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _stock_rt_tencent(codes: list[str]) -> dict[str, dict]:
    """腾讯 qt.gtimg.cn 批量个股(一次最多~60只)。返回 {裸码: quote}。"""
    out: dict[str, dict] = {}
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        q = ",".join(_tx_prefix(c) for c in chunk)
        try:
            raw = _get(f"https://qt.gtimg.cn/q={q}", 8, gbk=True)
        except Exception:
            continue
        for line in raw.strip().split("\n"):
            if '="' not in line:
                continue
            f = line.split('="', 1)[1].rstrip('";').split("~")
            if len(f) < 6:
                continue
            code = f[2]
            try:
                last = float(f[3]); prev = float(f[4])
                if last <= 0:
                    continue
                out[code] = {
                    "last_price": last, "prev_close": prev,
                    "open": float(f[5]) or None,
                    "high": float(f[33]) if len(f) > 33 and f[33] else None,
                    "low": float(f[34]) if len(f) > 34 and f[34] else None,
                    "volume": float(f[6]) if f[6] else None,
                    "amount": float(f[37]) * 10000 if len(f) > 37 and f[37] else None,
                    "change_pct": round((last / prev - 1) * 100, 4) if prev else 0.0,


                    "bid1": _fld(f, 9), "ask1": _fld(f, 19),
                }
            except (ValueError, IndexError):
                continue
    return out


def _stock_rt_sina(codes: list[str]) -> dict[str, dict]:
    """新浪 hq.sinajs.cn 批量个股。返回 {裸码: quote}。"""
    out: dict[str, dict] = {}
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        q = ",".join(_tx_prefix(c) for c in chunk)
        try:
            raw = _get(f"https://hq.sinajs.cn/list={q}", 8, gbk=True)
        except Exception:
            continue
        for line in raw.strip().split("\n"):
            if '="' not in line:
                continue
            head, body = line.split('="', 1)
            code = head.split("hq_str_")[-1][2:]
            f = body.rstrip('";').split(",")
            # 个股新浪: [名,今开,昨收,现价,最高,最低,买一,卖一,成交量,成交额,...]
            if len(f) < 10:
                continue
            try:
                last = float(f[3]); prev = float(f[2])
                if last <= 0:
                    continue
                out[code] = {
                    "last_price": last, "prev_close": prev,
                    "open": float(f[1]) or None, "high": float(f[4]) or None,
                    "low": float(f[5]) or None, "volume": float(f[8]) or None,
                    "amount": float(f[9]) or None,
                    "change_pct": round((last / prev - 1) * 100, 4) if prev else 0.0,


                    "bid1": _fld(f, 6), "ask1": _fld(f, 7),
                    "status": (f[32].strip() if len(f) > 32 else ""),
                }
            except (ValueError, IndexError):
                continue
    return out


def stock_realtime(symbols: list[str]) -> tuple[dict[str, dict], str]:
    '个股实时行情, 腾讯→新浪多源兜底(批量, 免费, 快)'
    codes = [str(s).split(".")[0].zfill(6) for s in symbols if s]
    if not codes:
        return {}, "none"
    for name, fn in (("tencent", _stock_rt_tencent), ("sina", _stock_rt_sina)):
        try:
            got = fn(codes)
        except Exception:
            got = {}
        if len(got) >= max(1, len(codes) // 2):
            return got, name
    return {}, "none"


UNTRADABLE_REASON = "停牌(盘口无挂单)"

def quote_tradable(q: dict) -> bool | None:
    '单只行情此刻能否成交'
    bid1, ask1 = q.get("bid1"), q.get("ask1")
    if bid1 is None and ask1 is None:
        return None
    return not ((bid1 or 0) <= 0 and (ask1 or 0) <= 0)


def _confirm_untradable_biying(codes: list[str]) -> set[str]:
    '免费源判不出时的兜底二次确认: 必盈五档 `/hsstock/real/five`(逐只 HTTP)'
    out: set[str] = set()
    if not codes:
        return out
    try:
        from app.config import settings as _settings
        from app.data_providers.registry import get_provider
        prov = get_provider(getattr(_settings, "data_provider", "biying"))
        fn = getattr(prov, "get_depth5", None)
        if fn is None:
            logger.warning("盘口兜底确认不可用(provider 无 get_depth5), %d 只判不出", len(codes))
            return out
        for c in codes:
            try:
                d = fn(c)
            except Exception as e:      # 单只失败不连累其它
                logger.warning("盘口兜底确认失败 %s: %s", c, str(e)[:80])
                continue
            if not d:
                continue
            asks = [x for x in (d.get("ask_volumes") or []) if x is not None]
            bids = [x for x in (d.get("bid_volumes") or []) if x is not None]
            if not asks and not bids:
                continue                # 没数据 ≠ 停牌
            if not any(asks) and not any(bids):
                out.add(c)
    except Exception as e:
        logger.warning("盘口兜底确认整体失败(按判不出处理): %s", str(e)[:120])
    return out


def _suspend_flag_biying(code: str) -> bool | None:
    '必盈日K的**权威停牌位** `sf`: True=停牌 / False=正常 / None=判不出'
    try:
        from app.config import settings as _settings
        from app.data_providers.registry import get_provider
        prov = get_provider(getattr(_settings, "data_provider", "biying"))
        fn = getattr(prov, "get_latest_bar", None)
        if fn is None:
            return None
        bar = fn(code)
    except Exception as e:
        logger.warning("停牌位兜底查询失败 %s: %s", code, str(e)[:80])
        return None
    if not isinstance(bar, dict) or bar.get("sf") is None:
        return None
    try:
        sf = int(bar["sf"])
    except (TypeError, ValueError):
        return None
    if sf == 1:
        return True
    # sf == 0: 只有当日K线才作数(见 docstring 的不对称说明)
    from app.services.trade_calendar import cn_now
    today = cn_now().date().isoformat()
    if str(bar.get("t") or "")[:10] != today:
        logger.warning("停牌位兜底拿到的是陈旧K线(%s≠%s), %s 按判不出处理",
                       str(bar.get("t"))[:10], today, code)
        return None
    return False


def untradable_codes(rt: dict[str, dict]) -> tuple[set[str], list[str]]:
    '一批实时行情里**此刻不可交易**的代码'
    bad: set[str] = set()
    unknown: list[str] = []
    for code, q in (rt or {}).items():
        verdict = quote_tradable(q or {})
        if verdict is False:
            bad.add(code)
        elif verdict is None:
            unknown.append(code)
    if unknown:
        # 第二层: 必盈五档
        confirmed = _confirm_untradable_biying(sorted(unknown))
        bad |= confirmed
        unknown = [c for c in unknown if c not in confirmed]
    if unknown:
        # 第三层: 必盈权威停牌位。前两层都没结论时才走到这里。
        still: list[str] = []
        for code in sorted(unknown):
            flag = _suspend_flag_biying(code)
            if flag is True:
                bad.add(code)
            elif flag is None:
                still.append(code)
        unknown = still
        if unknown:
            logger.warning("三层判据都判不出可交易性(免费源无盘口 + 必盈五档与停牌位"
                           "均未确认), 按可交易放行 %d 只: %s", len(unknown), unknown[:10])
    return bad, unknown
