'龙虎榜 API — 涨停狙击手核心支柱(游资席位/资金博弈)'
from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from pathlib import Path

import polars as pl
from fastapi import APIRouter, Query, Request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/lhb", tags=["lhb"])


_CACHE_TTL = 300.0
_read_cache: dict = {"path": None, "ts": 0.0, "data": None}


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.repo.store.data_dir)


def _read(path: Path, *, force: bool = False) -> pl.DataFrame:
    if not path.exists():
        return pl.DataFrame()
    key = str(path)
    now = time.time()
    if (not force and _read_cache["data"] is not None and _read_cache["path"] == key
            and now - _read_cache["ts"] < _CACHE_TTL):
        return _read_cache["data"]
    try:
        df = pl.read_parquet(path)
    except Exception as e:
        logger.warning("读取 lhb parquet 失败: %s", e)
        return pl.DataFrame()
    _read_cache.update(path=key, ts=now, data=df)
    return df


def lhb_items(data_dir, limit: int, offset: int, search: str, trade_date: str, *,
              force: bool = False) -> dict:
    """龙虎榜明细:按日期倒序、当日净买入降序。force=True 跳过读缓存(SWR 后台刷新用)。"""
    df = _read(Path(data_dir) / "lhb" / "lhb.parquet", force=force)
    if df.is_empty():
        return {"items": [], "total": 0, "latest_date": ""}

    df = df.with_columns(pl.col("date").cast(pl.Utf8))
    latest = df.select(pl.col("date").max()).item() if "date" in df.columns else ""

    if trade_date.strip():
        df = df.filter(pl.col("date") == trade_date.strip())
    kw = search.strip()
    if kw:
        df = df.filter(
            pl.col("symbol").str.contains(kw, literal=True)
            | pl.col("name").str.contains(kw, literal=True)
        )

    if "date" in df.columns and "net_amount" in df.columns:
        df = df.sort(["date", "net_amount"], descending=[True, True])

    rows = df.to_dicts()
    total = len(rows)
    page = rows[offset: offset + limit]
    items = [
        {
            "symbol": r.get("symbol", ""),
            "name": r.get("name", ""),
            "date": str(r.get("date", "")),
            "net_amount": float(r.get("net_amount", 0) or 0),
            "buy_amount": float(r.get("buy_amount", 0) or 0),
            "sell_amount": float(r.get("sell_amount", 0) or 0),
        }
        for r in page
    ]
    return {"items": items, "total": total, "latest_date": str(latest)}


@router.get("")
def list_lhb(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default=""),
    trade_date: str = Query(default=""),
):
    """龙虎榜明细:按日期倒序、当日净买入降序。"""
    return lhb_items(_data_dir(request), limit, offset, search, trade_date)


@router.get("/seats")
def seats(
    request: Request,
    code: str = Query(..., min_length=6, max_length=6),
    trade_date: str = Query(..., description="YYYY-MM-DD"),
):
    """某股某日的龙虎榜买卖席位明细 + 游资标识(按需拉东财, 本地缓存)。"""
    from app.services.lhb_sync import fetch_lhb_seats
    return fetch_lhb_seats(str(_data_dir(request)), code, trade_date)


@router.post("/sync")
def sync(
    request: Request,
    days: int = Query(default=30, ge=1, le=180),
):
    """手动拉取最近 days 天的龙虎榜(盘后调度器也会自动做)。"""
    from app.services.lhb_sync import sync_lhb

    dd = str(_data_dir(request))
    end = date.today()
    start = end - timedelta(days=days)
    written = sync_lhb(dd, start.isoformat(), end.isoformat())
    return {"status": "ok", "written": written, "start": start.isoformat(), "end": end.isoformat()}


@router.get("/seat_profiles")
def seat_profiles(request: Request):
    """游资席位画像: 各游资上榜次数/净买入/次日平均溢价/胜率(队列#8)。"""
    from app.services.seat_profile import build_profiles
    dd = Path(request.app.state.repo.store.data_dir)
    return build_profiles(dd, request.app.state.repo)


@router.get("/review")
async def lhb_review(request: Request, date: str = Query(default="")):
    """龙虎榜 AI 深度复盘(移植原始项目游资分析师提示词): 情绪定性/游资风格/核心个股意图/明日推演。
    按日缓存。date 空=最近有数据日。"""
    from app.services.lhb_review import generate_lhb_review
    return await generate_lhb_review(_data_dir(request), date or None)


@router.get("/seat_profiles/{dept}")
def seat_profile_detail(request: Request, dept: str):
    """单游资详细上榜记录。"""
    from app.services.seat_profile import dept_detail
    dd = Path(request.app.state.repo.store.data_dir)
    return dept_detail(dd, request.app.state.repo, dept)
