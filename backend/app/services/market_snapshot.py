'全市场实时快照'
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_FETCH_LOCK = threading.Lock()   # single-flight: 同一时刻只允许一个线程拉取(消除缓存击穿)
_CACHE: dict = {"ts": 0.0, "rows": []}
_TTL = 55.0  # 秒; 必盈 ssjy/all 限 1次/分, 缓存略小于 60s
_STALE_AFTER = 180.0    # 秒; 超过(≈3×TTL)标记 stale(拉取持续失败, 数据延时)
_MAX_USABLE = 1800.0    # 秒; 超过30分钟视为不可用 → 交由日线兜底(勿把旧快照当实时)

_ZTGC_CACHE: dict = {}   # date_str -> (ts, pool)
_ZTGC_TTL = 120.0        # 秒; 涨停股池盘中约10分钟更新, 缓存2分钟够


def _data_dir_hint():
    """快照模块无 repo 引用, 从 settings 取 data_dir(范围配置需要)。"""
    try:
        from app.config import settings
        return settings.data_dir
    except Exception:
        return None


def is_a_share(symbol: str, data_dir=None) -> bool:

    from app.services import universe
    return universe.in_monitor(symbol, data_dir=data_dir)


def _limit_threshold(code: str) -> float:
    """涨/跌停幅度阈值(%, 取绝对值): 主板≈10, 创业板/科创板≈20, 北交所≈30。"""
    c3 = code[:3]
    if c3 in ("300", "301", "688", "689"):
        return 19.4
    if c3 == "920" or code[:2] in ("83", "87", "88", "43"):
        return 29.4
    return 9.7


def get_snapshot() -> list[dict]:
    '全市场实时快照(≤1/分缓存)'
    now = time.time()
    with _LOCK:
        if _CACHE["rows"] and now - _CACHE["ts"] < _TTL:
            return _CACHE["rows"]
    with _FETCH_LOCK:
        # 二次确认: 等待 _FETCH_LOCK 期间可能已有线程刷新, 直接复用
        now = time.time()
        with _LOCK:
            if _CACHE["rows"] and now - _CACHE["ts"] < _TTL:
                return _CACHE["rows"]
        rows: list[dict] = []
        try:
            from app.config import settings
            from app.data_providers.registry import get_provider
            prov = get_provider(getattr(settings, "data_provider", "biying"))
            if hasattr(prov, "get_market_snapshot"):
                rows = prov.get_market_snapshot()
        except Exception as e:
            logger.debug("全市场快照拉取失败: %s", e)
        if rows:
            with _LOCK:
                _CACHE["rows"] = rows
                _CACHE["ts"] = now
            _persist_maybe(rows)
            return rows
        with _LOCK:
            return list(_CACHE["rows"])


_PERSIST_CACHE: dict = {"date": "", "rows": []}


def _persist_path():
    from pathlib import Path

    from app.config import settings
    return Path(settings.data_dir) / "market_snapshot_last.parquet"


def persist_closing_snapshot() -> dict:
    '**显式**落盘当日收盘快照(供盘后调度 job 调用)'
    rows = get_snapshot()
    if not rows:
        return {"status": "no_rows"}
    ok = _persist_maybe(rows, force=True)
    from app.services.trade_calendar import cn_now
    return {"status": "ok" if ok else "skipped", "rows": len(rows),
            "date": cn_now().date().isoformat()}


def _persist_maybe(rows: list[dict], force: bool = False) -> bool:

    try:
        from app.services.trade_calendar import cn_now
        now = cn_now()
        hm = now.hour * 60 + now.minute
        if len(rows) < 500:
            return False
        if not force and (now.weekday() >= 5
                          or not (14 * 60 + 55 <= hm <= 15 * 60 + 35)):
            return False
        import polars as pl
        df = pl.DataFrame([
            {"symbol": r.get("symbol"), "last_price": r.get("last_price"),
             "amount": r.get("amount"), "volume": r.get("volume"),
             "change_pct": (r.get("ext") or {}).get("change_pct"),
             "turnover_rate": (r.get("ext") or {}).get("turnover_rate")}
            for r in rows
        ]).with_columns(pl.lit(now.date().isoformat()).alias("date"))
        p = _persist_path()
        tmp = p.with_suffix(".parquet.tmp")
        df.write_parquet(tmp)
        tmp.replace(p)
        with _LOCK:
            _PERSIST_CACHE["date"] = ""      # 失效读缓存(下次读盘取新)
        logger.info("收盘快照已落盘: %d 只 @ %s", len(rows), now.date().isoformat())
        return True
    except Exception as e:
        logger.warning("收盘快照落盘失败(活跃换手榜将无数据): %s", e)
        return False


def load_persisted_snapshot(for_date: str) -> list[dict]:
    '读收盘持久快照; 仅当落盘日期==for_date 返回, 否则 []'
    with _LOCK:
        if _PERSIST_CACHE["date"] == for_date and _PERSIST_CACHE["rows"]:
            return list(_PERSIST_CACHE["rows"])
    p = _persist_path()
    if not p.exists():
        return []
    try:
        import polars as pl
        df = pl.read_parquet(p)
        if df.is_empty() or str(df["date"][0]) != for_date:
            return []
        rows = [
            {"symbol": r["symbol"], "last_price": r["last_price"], "amount": r["amount"],
             "volume": r["volume"],
             "ext": {"change_pct": r["change_pct"], "turnover_rate": r["turnover_rate"]}}
            for r in df.iter_rows(named=True)
        ]
        with _LOCK:
            _PERSIST_CACHE["date"] = for_date
            _PERSIST_CACHE["rows"] = rows
        return list(rows)
    except Exception as e:
        logger.debug("收盘快照读取失败: %s", e)
        return []


def snapshot_age_s() -> float | None:
    """当前缓存快照的陈旧秒数(距上次**成功**拉取); 无缓存返回 None。"""
    with _LOCK:
        if not _CACHE["rows"]:
            return None
        return time.time() - _CACHE["ts"]


def realtime_breadth() -> dict | None:
    """从全市场快照算 breadth 聚合(口径对齐 enriched)。

    快照不足(<500只)返回 None → 交由日线 enriched 兜底(勿显示"2涨2跌")。
    返回字段单位见模块 docstring。
    """
    rows = get_snapshot()
    if not rows:
        return None
    # 硬陈旧回退(评审R3 #1): 快照太旧(拉取持续失败/跨交易日)→ None → 交日线兜底,
    # 不把旧快照当实时。age = 距上次成功拉取的秒数。
    age = snapshot_age_s()
    if age is None or age > _MAX_USABLE:
        return None
    from app.services import universe as _uni
    _ucfg = _uni.load(_data_dir_hint())        # 循环外取一次(每股读配置太重)
    total = up = down = flat = strong_up = strong_down = 0
    limit_up = limit_down = 0
    sum_pct = 0.0
    total_amount = 0.0
    pcts: list[float] = []
    turnovers: list[float] = []
    for r in rows:
        ext = r.get("ext") or {}
        p = ext.get("change_pct")   # 百分数
        if p is None:
            continue

        if not _uni.in_monitor(str(r.get("symbol", "")), _ucfg):
            continue
        total += 1
        sum_pct += p
        pcts.append(p)
        amt = r.get("amount")       # cje 成交额(元, 与 enriched amount 同单位)
        if amt:
            total_amount += amt
        if p > 0:
            up += 1
        elif p < 0:
            down += 1
        else:
            flat += 1
        if p >= 3:
            strong_up += 1
        elif p <= -3:
            strong_down += 1
        code = str(r.get("symbol", "")).split(".")[0]
        th = _limit_threshold(code)
        if p >= th:
            limit_up += 1
        elif p <= -th:
            limit_down += 1
        tr = ext.get("turnover_rate")
        if tr is not None:
            turnovers.append(tr)
    # 有效行校验(评审R3 #5): 用**过滤后**的 total(有 change_pct 的行)判 <500,
    # 而非原始 len(rows) —— 防"500行原始但只1行有效"仍被当全市场快照。
    if total < 500:
        return None
    pcts.sort()
    median_pct_pctunit = pcts[len(pcts) // 2] if pcts else 0.0
    avg_turnover = sum(turnovers) / len(turnovers) if turnovers else 0.0
    high_turnover = sum(1 for v in turnovers if v >= 5)
    return {
        "total": total,
        "up": up,
        "down": down,
        "flat": flat,
        "up_pct": up / total * 100,
        "down_pct": down / total * 100,
        # 小数制(对齐 enriched): 百分数 /100
        "avg_pct": (sum_pct / total) / 100,
        "median_pct": median_pct_pctunit / 100,
        # 涨跌分布直方图用: 小数制 change_pct 列表(对齐 enriched pct_values)
        "pct_decimal": [p / 100 for p in pcts],
        "strong_up": strong_up,
        "strong_down": strong_down,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "avg_turnover": avg_turnover,
        "high_turnover": high_turnover,
        "total_amount": total_amount,
        "avg_amount": total_amount / total,
        "source": "realtime_snapshot",
        "ts": int(_CACHE["ts"]),
        "age_s": int(age),                 # 距上次成功拉取的秒数
        "stale": age > _STALE_AFTER,       # True=数据延时(拉取持续失败), UI 应标"延时"而非"实时"
    }


def get_limit_up_pool(date_str: str) -> list[dict]:
    """涨停股池(按日期缓存)。用于连板梯队盘中兜底。失败返回最近缓存(可能空)。"""
    now = time.time()
    ent = _ZTGC_CACHE.get(date_str)
    if ent and now - ent[0] < _ZTGC_TTL:
        return ent[1]
    pool: list[dict] = []
    try:
        from app.config import settings
        from app.data_providers.registry import get_provider
        prov = get_provider(getattr(settings, "data_provider", "biying"))
        if hasattr(prov, "get_limit_up_pool"):
            pool = prov.get_limit_up_pool(date_str)
    except Exception as e:
        logger.debug("涨停股池 ztgc 拉取失败: %s", e)
    if pool:
        _ZTGC_CACHE[date_str] = (now, pool)
        return pool
    return ent[1] if ent else []


def ztgc_ladder(date_str: str) -> dict | None:
    '从必盈涨停股池(ztgc)构建连板梯队 tiers(item2)'
    pool = get_limit_up_pool(date_str)
    if not pool:
        return None
    tiers: dict[int, list] = {}
    for p in pool:
        boards = int(p.get("boards") or 1) or 1
        cp = p.get("change_pct")
        tiers.setdefault(boards, []).append({
            "symbol": p.get("symbol"),
            "code": p.get("code"),
            "name": p.get("name", ""),
            "change_pct": (cp / 100) if cp is not None else None,   # 百分数→小数制
            "status": "limit_up",
            "boards": boards,
            "seal_amount": p.get("seal_amount"),
            "first_seal_time": p.get("first_seal_time"),
            "break_count": p.get("break_count"),
            "turnover_rate": p.get("turnover_rate"),
        })
    tier_list = [{"boards": n, "count": len(s), "stocks": s}
                 for n, s in sorted(tiers.items(), key=lambda x: -x[0])]
    return {
        "tiers": tier_list,
        "count": len(pool),
        "max_boards": max((int(p.get("boards") or 0) for p in pool), default=0),
        "source": "ztgc",
    }
