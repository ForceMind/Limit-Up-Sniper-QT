'龙虎榜(LHB)同步 — 东方财富数据中心(历史数据, 支持日期范围回填)'
from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from pathlib import Path

import polars as pl

from app.datacore.repository import _atomic_write_parquet

logger = logging.getLogger(__name__)

EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://data.eastmoney.com/stock/tradedetail.html",
}


def _get(params: dict, timeout: int = 20) -> dict:
    url = f"{EM_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_lhb(start_date: str, end_date: str, max_pages: int = 50) -> pl.DataFrame:
    """拉 [start_date, end_date] 的龙虎榜汇总(净买入)。日期格式 YYYY-MM-DD。"""
    rows: list[dict] = []
    for page in range(1, max_pages + 1):
        params = {
            "sortColumns": "TRADE_DATE,SECURITY_CODE",
            "sortTypes": "-1,1",
            "pageSize": "500",
            "pageNumber": str(page),
            "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT",
            "source": "WEB",
            "client": "WEB",
            "filter": f"(TRADE_DATE<='{end_date}')(TRADE_DATE>='{start_date}')",
        }
        try:
            resp = _get(params)
        except Exception as e:
            logger.warning("龙虎榜第 %d 页抓取失败: %s", page, e)
            break
        data = (resp.get("result") or {}).get("data") if isinstance(resp, dict) else None
        if not data:
            break
        for r in data:
            code = str(r.get("SECURITY_CODE") or "").strip()
            td = str(r.get("TRADE_DATE") or "")[:10]
            if not code or not td:
                continue
            rows.append(
                {
                    "symbol": code,
                    "name": str(r.get("SECURITY_NAME_ABBR") or "").strip(),
                    "date": td,
                    "net_amount": float(r.get("BILLBOARD_NET_AMT") or 0),
                    "buy_amount": float(r.get("BILLBOARD_BUY_AMT") or 0),
                    "sell_amount": float(r.get("BILLBOARD_SELL_AMT") or 0),
                }
            )
        if len(data) < 500:
            break
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows).with_columns(pl.col("date").cast(pl.Date, strict=False)).unique(["symbol", "date"])


def sync_lhb(data_dir, start_date: str, end_date: str) -> int:
    """拉取并合并进 data/lhb/lhb.parquet。返回本次写入行数。"""
    df = fetch_lhb(start_date, end_date)
    if df.is_empty():
        return 0
    out = Path(data_dir) / "lhb" / "lhb.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        try:
            old = pl.read_parquet(out)
            df = pl.concat([old, df], how="diagonal_relaxed").unique(["symbol", "date"], keep="last")
        except Exception as e:


            logger.warning("lhb.parquet 损坏, 备份 .corrupt 后用本次数据重建: %s", str(e)[:120])
            try:
                out.replace(out.with_suffix(".parquet.corrupt"))
            except OSError:
                pass


    _atomic_write_parquet(df.sort(["date", "symbol"]), out)
    logger.info("龙虎榜已同步: %d 行 → %s", df.height, out)
    return df.height


_SEATS_MAP: dict[str, str] | None = None


def _seats_map() -> dict[str, str]:
    global _SEATS_MAP
    if _SEATS_MAP is None:
        try:
            from app.config import settings
            seed = settings.data_dir / "imports" / "lhb_seats.json"
            _SEATS_MAP = json.loads(seed.read_text(encoding="utf-8"))
        except Exception:
            _SEATS_MAP = {}
    return _SEATS_MAP


def tag_seat(dept_name: str) -> str:
    """营业部 → 游资标识。精确匹配优先, 再做包含式兜底(名称写法差异)。"""
    m = _seats_map()
    name = (dept_name or "").strip()
    if not name:
        return ""
    if name in m:
        return m[name]
    for k, v in m.items():
        # 关键词兜底: 去掉"股份有限公司"等后仍互相包含
        short_k = k.replace("股份有限公司", "").replace("有限责任公司", "").replace("有限公司", "")
        short_n = name.replace("股份有限公司", "").replace("有限责任公司", "").replace("有限公司", "")
        if short_k and (short_k in short_n or short_n in short_k):
            return v
    if "机构专用" in name:
        return "机构"
    if "深股通" in name or "沪股通" in name:
        return "北向资金"
    if "量化" in name:
        return "量化"
    return ""


def fetch_lhb_seats(data_dir, code: str, trade_date: str) -> dict:
    """拉某股某日龙虎榜买卖席位(带缓存)。返回 {buy: [...], sell: [...]}。

    每席位: {dept, buy, sell, net, tag}(金额元; tag=游资标识, 空=未识别)。
    """
    cache_dir = Path(data_dir) / "lhb" / "seats"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"{trade_date}_{code}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            pass

    def _pull(report: str) -> list[dict]:
        params = {
            "reportName": report,
            "columns": "SECURITY_CODE,TRADE_DATE,OPERATEDEPT_NAME,BUY,SELL,NET",
            "filter": f'(SECURITY_CODE="{code}")(TRADE_DATE=\'{trade_date}\')',
            "pageSize": "10", "pageNumber": "1",
            "sortColumns": "BUY" if "BUY" in report else "SELL",
            "sortTypes": "-1", "source": "WEB", "client": "WEB",
        }
        try:
            resp = _get(params)
        except Exception as e:
            logger.info("龙虎榜席位抓取失败 %s: %s", report, e)
            return []
        rows = []
        for r in ((resp.get("result") or {}).get("data") or []):
            dept = str(r.get("OPERATEDEPT_NAME") or "").strip()
            rows.append({
                "dept": dept,
                "buy": float(r.get("BUY") or 0),
                "sell": float(r.get("SELL") or 0),
                "net": float(r.get("NET") or 0),
                "tag": tag_seat(dept),
            })
        return rows

    result = {
        "code": code, "date": trade_date,
        "buy": _pull("RPT_BILLBOARD_DAILYDETAILSBUY"),
        "sell": _pull("RPT_BILLBOARD_DAILYDETAILSSELL"),
    }
    if result["buy"] or result["sell"]:
        cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result
