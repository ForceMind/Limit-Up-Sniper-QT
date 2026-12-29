'新闻 AI 结构化分析 — 用配置的 AI(DeepSeek)提取个股关联 + 情绪'
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
from pathlib import Path
from uuid import uuid4

import polars as pl

from app.services.ai_provider import (
    ai_configured,
    current_ai_provider,
    current_ai_sequential,
    generate_ai_text,
)

logger = logging.getLogger(__name__)


_SYS = (
    "你是A股顶级游资操盘手。给定若干条财经快讯, 逐条判断其对A股个股的交易价值。\n"
    "对每条输出: 关联股票代码(6位, 若明确)与名称, 核心概念, 情绪(利好/利空/中性), "
    "分类(重大政策/行业动态/公司公告/市场异动/宏观数据/其他), 综合评分(0-10), 一句话理由。\n"
    "【评分标准(score 0-10, 基于以下维度综合, 不要随意给分)】\n"
    "1. 新闻重磅度(40%): 是否国家级政策/行业重大突破/突发利好? 普通消息<6, 重磅>8。\n"
    "2. 题材主流度(30%): 是否契合当前热门主线(从这批快讯里判断哪些题材最集中)? 非主线扣分。\n"
    "3. 个股辨识度(30%): 是否龙头/老妖股/人气股? 杂毛股扣分。\n"
    "注意: 普通利好且非主线, 分数不超过7.0; 只有绝对龙头或特大利好才能超过9.0; 利空/无关给低分。\n"
    "只输出JSON数组, 每元素形如 "
    '{"idx":0,"codes":["600519"],"names":["贵州茅台"],"concept":"白酒","sentiment":"利好","category":"公司公告","score":8.5,"reason":"..."}。'
    "无关个股的条目 codes 留空数组、score 给0。不要输出JSON以外的任何文字。"
)


def _extract_json(text: str):
    '解析 AI 返回的 JSON 数组; 整块解析不了时**逐个对象抢救**, 不要整块丢'
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass                      # 落到下面逐对象抢救
    return _salvage_objects(text)


def _salvage_objects(text: str) -> list:
    '从(可能被截断的)文本里逐个抠出**完整**的 {...} 并解析, 跳过写了一半的那个'
    out: list = []
    depth, start = 0, -1
    in_str = esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    obj = json.loads(text[start:i + 1])
                except Exception:
                    obj = None
                if isinstance(obj, dict):
                    out.append(obj)
                start = -1
    return out


def _safe_score(v) -> float:
    '评分 0-10 容错解析(AI 可能给字符串/超范围/非有限值)'
    try:
        s = float(v)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(s):       # nan/±inf: 无法比较大小, 一律当没有评分
        return 0.0
    return max(0.0, min(10.0, s))


def _norm_str_list(v, field: str, news_id: str = "") -> list[str]:
    '把 AI 返回的 codes/names 规范成 `list[str]`'
    if v is None or v == "":
        return []
    if isinstance(v, str):
        # 也告警: AI 没按 schema 给数组本身就是要盯的信号(且这条曾静默污染前端)
        logger.warning("news ai %s 字段是字符串而非数组(news_id=%s), 按逗号拆分: %.80r",
                       field, news_id or "?", v)
        items: list = v.split(",")
    elif isinstance(v, (list, tuple)):
        items = list(v)
    else:                          # dict/数字等: 没有可用结构, 整个字段作废
        logger.warning("news ai %s 字段结构非法(%s), 已丢弃: %.80r",
                       field, type(v).__name__, v)
        return []
    out: list[str] = []
    bad: list = []
    for x in items:
        if isinstance(x, str):
            s = x
        elif isinstance(x, int) and not isinstance(x, bool):


            s = str(x)
            bad.append(x)
        else:
            bad.append(x)
            continue
        # 每个元素也要按逗号拆: 逗号是存储层的分隔符, 元素里混进逗号会让
        # "写入时一个元素、读回来两个" —— 拆干净才能保证往返一致。
        out.extend(p for p in (t.strip() for t in s.split(",")) if p)
    if bad:
        logger.warning("news ai %s 字段含非字符串元素(news_id=%s), 已转换/丢弃: %.80r",
                       field, news_id or "?", bad)
    return out


_CHUNK = 15

_CONCURRENCY = 12


async def analyze_news_batch(news: list[dict], *,
                             priority: str = "news_backlog") -> list[dict]:
    'news: [{id,title,content,...}]'
    if not news:
        return []
    if not ai_configured():


        logger.warning("新闻AI分析跳过: AI 未配置(provider=%s, 去设置页填 API Key), "
                       "本批 %d 条**未被分析**", current_ai_provider(), len(news))
        return []
    chunks = [news[i:i + _CHUNK] for i in range(0, len(news), _CHUNK)]

    if current_ai_sequential():
        out: list[dict] = []
        for chunk in chunks:
            out.extend(await _analyze_chunk(chunk, priority))
        return out

    sem = asyncio.Semaphore(_CONCURRENCY)

    async def _guarded(chunk: list[dict]) -> list[dict]:
        async with sem:
            return await _analyze_chunk(chunk, priority)


    if len(chunks) <= 1:
        return await _analyze_chunk(chunks[0], priority) if chunks else []
    head = await _analyze_chunk(chunks[0], priority)
    rest = await asyncio.gather(*[_guarded(c) for c in chunks[1:]])   # gather 保序
    out = list(head)
    for r in rest:
        out.extend(r)
    return out


def _multi_source_hint(n: dict) -> str:
    '多源转发提示前缀'
    try:
        count = int(n.get("source_count") or 1)
    except (TypeError, ValueError):
        return ""
    return f"[{count}家媒体报道] " if count > 1 else ""


async def _analyze_chunk(news: list[dict], priority: str = "news_backlog") -> list[dict]:
    """单次AI调用分析一小块(≤_CHUNK)。响应非空但解析0条(截断/格式异常)时折半重试一次。"""
    if not news:
        return []
    lines = [f"{i}. {_multi_source_hint(n)}{n.get('title','')}" for i, n in enumerate(news)]
    user = "以下是快讯列表:\n" + "\n".join(lines)
    try:
        resp = await generate_ai_text(
            [{"role": "system", "content": _SYS}, {"role": "user", "content": user}],
            temperature=0.2,
            max_tokens=4000,   # 分块后每次≤15条, 输出约1500token, 4000 充裕
            # priority 直接进 purpose(额度闸按它分级, 审计里也看得见是哪一路)
            purpose=f"{priority}:新闻结构化分析({len(news)}条)",
            function="新闻AI分析",
        )
    except Exception as e:
        logger.warning("news ai 分析失败: %s", e)
        return []
    parsed = _extract_json(resp)
    if not parsed and resp and len(news) > 1:
        # 响应非空但解析0条(截断/格式) → 折半重试(结构性兜底; len==1 不再拆, 避免无限递归)
        logger.warning("news ai 解析0条(响应%d字符), 折半重试 %d→%d+%d",
                       len(resp), len(news), len(news) // 2, len(news) - len(news) // 2)
        mid = len(news) // 2
        return (await _analyze_chunk(news[:mid], priority)) + (await _analyze_chunk(news[mid:], priority))
    out = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        idx = item.get("idx")
        if not isinstance(idx, int) or idx < 0 or idx >= len(news):
            continue
        nid = str(news[idx].get("id") or "")
        out.append(
            {
                "news_id": nid,
                "title": news[idx].get("title", ""),


                "codes": _norm_str_list(item.get("codes"), "codes", nid),
                "names": _norm_str_list(item.get("names"), "names", nid),
                "concept": item.get("concept") or "",
                "sentiment": item.get("sentiment") or "中性",
                "category": item.get("category") or "其他",
                "score": _safe_score(item.get("score")),
                "reason": item.get("reason") or "",
            }
        )
    return out


_ARCHIVE_NAME = "news_ai.parquet"
_DELTA_NAME = "news_ai_delta.parquet"
_DELTA_COMPACT_ROWS = 20_000

_AI_WRITE_LOCK = threading.RLock()


def _ai_paths(data_dir) -> tuple[Path, Path]:
    nd = Path(data_dir) / "news"
    return nd / _ARCHIVE_NAME, nd / _DELTA_NAME


def _safe_read(p: Path) -> pl.DataFrame:
    """读一份 parquet; 损坏则备份 .corrupt 后当空处理(可自愈, 同 news_sync)。"""
    if not p.exists():
        return pl.DataFrame()
    try:
        return pl.read_parquet(p)
    except Exception as e:
        logger.warning("%s 损坏, 备份.corrupt并当空: %s", p.name, e)
        try:
            p.replace(p.with_suffix(".parquet.corrupt"))
        except Exception:
            pass
        return pl.DataFrame()


def _atomic_write(df: pl.DataFrame, out: Path) -> None:
    from app.role import assert_can_write_news
    assert_can_write_news()

    tmp = out.with_suffix(f".parquet.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        df.write_parquet(tmp)
        tmp.replace(out)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_analysis(data_dir) -> pl.DataFrame:
    """**全部 AI 分析结果的唯一读出口**(archive + delta 合并, 同 id 以 delta 为准)。"""
    archive, delta = _ai_paths(data_dir)
    frames = [df for df in (_safe_read(archive), _safe_read(delta)) if not df.is_empty()]
    if not frames:
        return pl.DataFrame()
    if len(frames) == 1:
        return frames[0]
    return pl.concat(frames, how="diagonal_relaxed").unique(["news_id"], keep="last")


def analyzed_ids(data_dir) -> set[str]:
    """已分析的 news_id 集合。只物化 news_id 一列, 不把整张分析表抬进内存。"""
    out: set[str] = set()
    for p in _ai_paths(data_dir):
        if not p.exists():
            continue
        try:
            out |= set(pl.scan_parquet(p).select("news_id").collect()["news_id"]
                       .cast(pl.Utf8).to_list())
        except Exception as e:
            logger.warning("读 %s 的 news_id 失败(按未分析处理): %s", p.name, e)
    return out


def compact_analysis(data_dir) -> int:
    '把 delta 合并进 archive 并删除 delta'
    archive, delta = _ai_paths(data_dir)
    with _AI_WRITE_LOCK:        # 与 persist 整体互斥, 否则窗口期的新分析会被删掉
        d = _safe_read(delta)
        if d.is_empty():
            return _safe_read(archive).height
        old = _safe_read(archive)
        merged = (d if old.is_empty()
                  else pl.concat([old, d], how="diagonal_relaxed")
                  .unique(["news_id"], keep="last"))
        archive.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(merged, archive)
        try:
            delta.unlink()
        except OSError:
            pass
        return merged.height


def persist_analysis(data_dir, records: list[dict]) -> int:
    '写 AI 分析结果(**只写 delta**), 返回本次写入的记录数'
    if not records:
        return 0
    archive, delta = _ai_paths(data_dir)
    archive.parent.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(
        [
            {
                "news_id": r["news_id"],
                "title": r["title"],
                # 在**存储边界**再规范一次(而不是只信调用方): 这里是 codes/names 变成
                # 逗号串、score 变成落库浮点的唯一出口, 手工构造记录的调用方绕过
                # _analyze_chunk 也不该能把 "6,0,0,5,1,9" 或 nan 写进 parquet。
                "codes": ",".join(_norm_str_list(r.get("codes"), "codes", r["news_id"])),
                "names": ",".join(_norm_str_list(r.get("names"), "names", r["news_id"])),
                "concept": r.get("concept", ""),
                "sentiment": r["sentiment"],
                "category": r.get("category", "其他"),
                "score": _safe_score(r.get("score")),
                "reason": r["reason"],
            }
            for r in records
        ]
    )
    n = df.height
    with _AI_WRITE_LOCK:      # 读-改-写整体互斥, 否则并发下后写覆盖先写
        old = _safe_read(delta)     # 只读 delta(小), 不再抬整张 archive
        if not old.is_empty():
            df = pl.concat([old, df], how="diagonal_relaxed").unique(["news_id"], keep="last")
        _atomic_write(df, delta)
        if df.height >= _DELTA_COMPACT_ROWS:
            compact_analysis(data_dir)      # 同一把 RLock, 重入安全
    return n


def backlog_should_defer(now, *, trading_day: bool, peak_spec: str) -> tuple[bool, str]:
    '积压分析要不要给高峰计费时段让路(纯函数, 返回 (是否让路, 中文原因))'
    from app.services import ai_peak
    if not ai_peak.parse_windows(peak_spec):
        return False, ""
    if not ai_peak.is_peak(now, spec=peak_spec):
        return False, ""
    if trading_day and (now.hour * 60 + now.minute) < 16 * 60 + 45:
        return False, ""       # 交易依赖优先于省钱, 见①
    return True, f"高峰计费时段({peak_spec}), 积压分析让路至空闲时段"


def run_backlog_analysis(data_dir, max_batches: int = 20, batch_size: int = 180,
                         since_hours: float | None = None) -> tuple[int, int]:
    '分析未分析的新闻积压(近端优先), 限流分批'

    if not ai_configured():
        logger.warning("run_backlog_analysis: AI 未配置, 跳过")
        return (0, 0)
    nd = Path(data_dir) / "news"
    # 读 archive+delta(评审R6 #5): 原只读 news.parquet, 新 delta 里的新闻要等 compaction
    # 才进分析队列 → 最新新闻长时间不被 AI 分析。走统一入口。
    from app.services.news_sync import load_news
    news = load_news(data_dir)
    if news.is_empty():
        return (0, 0)


    done = analyzed_ids(data_dir)
    if "time" in news.columns:
        news = news.sort("time", descending=True)
        if since_hours is not None:
            from datetime import datetime, timedelta
            cutoff = (datetime.now() - timedelta(hours=since_hours)).strftime("%Y-%m-%d %H:%M:%S")
            news = news.filter(pl.col("time") >= cutoff)
    pending = [r for r in news.to_dicts() if str(r.get("id")) not in done]
    logger.info("新闻AI分析: 未分析 %d 条, 本次最多 %d 批(每批%d)", len(pending), max_batches, batch_size)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    # 积累 ~PERSIST_EVERY 条再落盘一次 —— persist_analysis 每次重读+重写整个 news_ai.parquet,
    # 16万回填若每批(60条)落一次盘 = O(n²) 重读重写(慢+吃内存, 曾OOM)。批量落盘降10倍+。
    PERSIST_EVERY = 900
    acc: list[dict] = []
    added = 0
    try:
        for b in range(max_batches):
            chunk = pending[b * batch_size:(b + 1) * batch_size]
            if not chunk:
                break
            recs = loop.run_until_complete(analyze_news_batch(chunk))
            acc.extend(recs)
            added += len(recs)
            logger.info("新闻AI分析: 第%d批 +%d 条(累计新增%d)", b + 1, len(recs), added)
            if len(acc) >= PERSIST_EVERY:
                persist_analysis(str(data_dir), acc)
                acc = []
        if acc:
            persist_analysis(str(data_dir), acc)
    finally:
        loop.close()
    logger.info("新闻AI分析: 完成, 新增 %d 条", added)
    return (len(pending), added)
