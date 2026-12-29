'游资席位画像(队列#8)'
from __future__ import annotations

import json
import logging
from collections import defaultdict
from pathlib import Path

logger = logging.getLogger(__name__)


def _next_day_return(repo, code: str, trade_date: str) -> float | None:
    try:
        rows = repo.execute_all(
            "SELECT date, close FROM kline_daily WHERE symbol=? AND date>=? ORDER BY date LIMIT 2",
            [code, trade_date])
        if len(rows) >= 2 and rows[0][1] and rows[0][1] > 0:
            return (float(rows[1][1]) / float(rows[0][1]) - 1) * 100
    except Exception:
        pass
    return None


def build_profiles(data_dir, repo) -> dict:
    """扫描席位缓存, 按游资/营业部聚合画像。"""
    seats_dir = Path(data_dir) / "lhb" / "seats"
    if not seats_dir.exists():
        return {"profiles": [], "note": "暂无席位数据(龙虎榜页拉取席位后积累)"}
    agg: dict = defaultdict(lambda: {"appearances": 0, "buy_amount": 0.0, "net": 0.0,
                                     "next_rets": [], "stocks": set(), "tag": ""})
    for f in seats_dir.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        code, td = d.get("code", ""), d.get("date", "")
        nret = _next_day_return(repo, code, td) if code and td else None
        for side in ("buy", "sell"):
            for row in d.get(side, []):
                dept = row.get("dept", "")
                if not dept:
                    continue
                a = agg[dept]
                a["tag"] = row.get("tag", "")
                if side == "buy":
                    a["appearances"] += 1
                    a["buy_amount"] += float(row.get("buy", 0) or 0)
                    a["stocks"].add(code)
                    if nret is not None:
                        a["next_rets"].append(nret)
                a["net"] += float(row.get("net", 0) or 0)
    profiles = []
    for dept, a in agg.items():
        rets = a["next_rets"]
        profiles.append({
            "dept": dept, "tag": a["tag"], "appearances": a["appearances"],
            "buy_amount_yi": round(a["buy_amount"] / 1e8, 2),
            "net_yi": round(a["net"] / 1e8, 2),
            "stocks": len(a["stocks"]),
            "avg_next_ret": round(sum(rets) / len(rets), 2) if rets else None,
            "win_rate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1) if rets else None,
            "samples": len(rets),
        })
    profiles.sort(key=lambda x: -x["appearances"])
    return {"profiles": profiles[:100], "total_depts": len(profiles)}


def dept_detail(data_dir, repo, dept: str) -> dict:
    """单个游资的详细上榜记录。"""
    seats_dir = Path(data_dir) / "lhb" / "seats"
    records = []
    if seats_dir.exists():
        for f in seats_dir.glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            code, td = d.get("code", ""), d.get("date", "")
            for side in ("buy", "sell"):
                for row in d.get(side, []):
                    if row.get("dept") == dept:
                        records.append({"date": td, "code": code, "side": side,
                                        "buy": row.get("buy"), "sell": row.get("sell"),
                                        "net": row.get("net"),
                                        "next_ret": _next_day_return(repo, code, td)})
    records.sort(key=lambda x: str(x.get("date", "")), reverse=True)
    return {"dept": dept, "records": records[:50]}
