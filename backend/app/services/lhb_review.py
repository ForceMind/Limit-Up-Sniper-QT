'龙虎榜 AI 深度复盘 — 移植 Limit-Up-Sniper-Commercial 的资深龙虎榜分析师提示词'
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import polars as pl

from app.services.ai_provider import ai_configured, generate_ai_text

logger = logging.getLogger(__name__)

_LHB_SYS = """你是一位资深的A股龙虎榜分析师。请根据提供的龙虎榜数据，撰写一份【{date} 龙虎榜深度复盘】。

【分析数据】
{summary}

【分析要求】
1. **市场情绪定性**: 基于大额榜单和游资出手力度，判断今日情绪是冰点、回暖还是高潮？
2. **游资风格点评**: 哪些知名游资在主导行情？他们的风格是锁仓还是一日游？
3. **核心个股逻辑**: 挑选 2-3 只最具代表性的个股，分析主力资金意图（机构抱团还是游资接力）。
4. **明日推演**: 资金在大举进攻哪个方向？明日应该关注什么？

【输出格式】请以 Markdown 输出，包含以下章节：
### 1. 情绪与游资综述
### 2. 核心席位大解密
### 3. 明日风向标
只输出复盘正文，不要额外说明。"""

_CACHE: dict = {}   # date -> (ts, result)
_TTL = 3600.0       # 秒; 同一天复盘缓存1小时


def _seat_hotmoney(data_dir, date_str: str, code: str) -> str:
    """读某股当日席位缓存, 返回买方游资标识拼接(无缓存/无标识返回空)。"""
    plain = str(code).split(".")[0]
    p = Path(data_dir) / "lhb" / "seats" / f"{date_str}_{plain}.json"
    if not p.exists():
        return ""
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return ""
    tags = []
    for s in (d.get("buy") or [])[:3]:
        tag = s.get("tag") or ""
        if tag:
            tags.append(tag)
    return ("买方游资: " + "/".join(tags)) if tags else ""


def _build_summary(data_dir, date_str: str | None) -> tuple[str, str]:
    """构建龙虎榜复盘输入摘要。返回 (实际日期, summary文本)。"""
    p = Path(data_dir) / "lhb" / "lhb.parquet"
    if not p.exists():
        return ("", "")
    try:
        df = pl.read_parquet(p)
    except Exception:
        return ("", "")
    if df.is_empty() or "date" not in df.columns:
        return ("", "")
    # date 列可能是 Date 类型, 统一转字符串(YYYY-MM-DD)再比较
    df = df.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10).alias("date"))
    target = date_str or str(df["date"].max())
    day = df.filter(pl.col("date") == target)
    if day.is_empty():
        target = str(df["date"].max())
        day = df.filter(pl.col("date") == target)
    if day.is_empty():
        return (target, "")
    rows = day.sort("net_amount", descending=True).to_dicts()
    lines = [f"今日({target})龙虎榜共 {len(rows)} 只上榜。", "", "【净买入榜 TOP12】"]
    for r in rows[:12]:
        net = (r.get("net_amount") or 0) / 1e8
        buy = (r.get("buy_amount") or 0) / 1e8
        sell = (r.get("sell_amount") or 0) / 1e8
        hm = _seat_hotmoney(data_dir, target, r.get("symbol", ""))
        lines.append(f"- {r.get('name','')}({r.get('symbol','')}) 净买入{net:+.2f}亿"
                     f"(买{buy:.2f}/卖{sell:.2f}){(' ' + hm) if hm else ''}")
    lines.append("")
    lines.append("【净卖出榜 TOP6】")
    for r in rows[-6:][::-1]:
        net = (r.get("net_amount") or 0) / 1e8
        lines.append(f"- {r.get('name','')}({r.get('symbol','')}) 净卖出{net:.2f}亿")
    return (target, "\n".join(lines))


async def generate_lhb_review(data_dir, date_str: str | None = None, use_cache: bool = True) -> dict:
    """生成龙虎榜 AI 深度复盘(Markdown)。按日缓存。"""
    target, summary = _build_summary(data_dir, date_str)
    if not summary:
        return {"date": target, "review": "", "error": "无龙虎榜数据"}
    now = time.time()
    if use_cache:
        ent = _CACHE.get(target)
        if ent and now - ent[0] < _TTL:
            return ent[1]
    if not ai_configured():
        return {"date": target, "review": "", "summary": summary, "error": "AI 未配置"}
    try:
        review = await generate_ai_text(
            [{"role": "user", "content": _LHB_SYS.format(date=target, summary=summary)}],
            temperature=0.3, max_tokens=2000,
            purpose=f"龙虎榜深度复盘({target})", function="龙虎榜AI复盘")
    except Exception as e:
        logger.warning("龙虎榜复盘失败: %s", e)
        return {"date": target, "review": "", "summary": summary, "error": str(e)[:150]}
    result = {"date": target, "review": review, "summary": summary}
    _CACHE[target] = (now, result)
    return result
