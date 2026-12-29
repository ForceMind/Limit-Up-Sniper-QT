'新闻同步 — 东方财富快讯(实时流, 往前累积)'
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import polars as pl

from app.data_providers import http_client
from app.services import news_dedup

logger = logging.getLogger(__name__)

EM_FAST_NEWS = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://kuaixun.eastmoney.com/7_24.html",
}


def _get(params: dict, timeout: int = 12) -> dict:
    url = f"{EM_FAST_NEWS}?{urllib.parse.urlencode(params)}"
    src = http_client.get_source("news:eastmoney", rpm=300, headers=_HEADERS)
    return src.get_json(url, timeout=timeout)


def fetch_recent_news(pages: int = 3, page_size: int = 100) -> pl.DataFrame:
    """拉最近快讯(东财 7x24)。翻页有限(实时流), 主要取当下最新。"""
    rows: list[dict] = []
    sort_end = ""
    seen: set[str] = set()
    for _ in range(max(1, pages)):
        params = {
            "client": "web", "biz": "web_724", "fastColumn": "102",
            "sortEnd": sort_end, "pageSize": page_size,
            "req_trace": str(int(time.time() * 1000)),
        }
        try:
            resp = _get(params)
        except Exception as e:
            logger.warning("东财快讯拉取失败: %s", e)
            break
        data = (resp.get("data") or {}).get("fastNewsList") if isinstance(resp, dict) else None
        if not data:
            break
        last_code = ""
        for r in data:
            code = str(r.get("code") or r.get("id") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            last_code = code
            ts = r.get("showTime") or r.get("time") or ""
            title = str(r.get("title") or r.get("digest") or "").strip()
            if not title:
                continue
            rows.append(
                {
                    "id": code,
                    "time": str(ts)[:19],
                    "title": title,
                    "content": str(r.get("content") or r.get("digest") or "").strip(),
                    "source": "eastmoney",
                }
            )
        if not last_code:
            break
        sort_end = last_code
        time.sleep(0.2)
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows).unique(["id"])


class NewsSourceError(RuntimeError):
    '单个新闻源拉取失败'

    def __init__(self, source: str, detail: str):
        self.source = source
        self.detail = detail
        super().__init__(f"{source}: {detail}")


_CLS_SV = "8.7.9"


def _cls_sign(params: dict) -> str:
    qs = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.md5(hashlib.sha1(qs.encode()).hexdigest().encode()).hexdigest()


def _fetch_cls(limit: int = 100) -> list[dict]:
    '财联社电报'
    params = {
        "app": "CailianpressWeb", "os": "web", "sv": _CLS_SV,
        "name": "telegraphList", "category": "", "lastTime": "",
        "rn": str(limit), "subscribedColumnIds": "",
    }
    qs = "&".join(f"{k}={params[k]}" for k in sorted(params))
    url = f"https://www.cls.cn/api/cache?{qs}&sign={_cls_sign(params)}"
    src = http_client.get_source("news:cls", rpm=300, headers={
        "User-Agent": _HEADERS["User-Agent"], "Referer": "https://www.cls.cn/telegraph"})
    try:
        data = src.get_json(url, timeout=10)
    except Exception as e:
        raise NewsSourceError("cls", f"{type(e).__name__}: {str(e)[:160]}") from e
    if str(data.get("errno", 0)) not in ("0", "None"):
        raise NewsSourceError("cls", f"接口返回 errno={data.get('errno')}")
    rows = []
    for it in ((data.get("data") or {}).get("roll_data") or []):
        nid = str(it.get("id") or "")
        title = str(it.get("title") or it.get("brief") or "").strip()
        if not nid or not title:
            continue
        ts = it.get("ctime")
        t = datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
        rows.append({"id": f"cls_{nid}", "time": t, "title": title,
                     "content": str(it.get("content") or it.get("brief") or "").strip()[:1000],
                     "source": "cls"})
    return rows


def _fetch_sina(limit: int = 100) -> list[dict]:
    """新浪财经 7x24 直播(公开 zhibo 接口)。"""
    url = ("https://zhibo.sina.com.cn/api/zhibo/feed?callback=&page=1"
           f"&page_size={min(limit, 100)}&zhibo_id=152&tag_id=0&dire=f&dpc=1")
    src = http_client.get_source("news:sina", rpm=300, headers={
        "User-Agent": _HEADERS["User-Agent"],
        "Referer": "https://finance.sina.com.cn/7x24/"})
    try:
        data = src.get_json(url, timeout=10)
    except Exception as e:
        logger.info("新浪(sina)快讯拉取失败: %s", e)
        return []
    rows = []
    feed = (((data.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    for it in feed:
        nid = str(it.get("id") or "")
        text = str(it.get("rich_text") or "").strip()
        if not nid or not text:
            continue
        title = text.split("】")[0].lstrip("【") if text.startswith("【") else text[:60]
        rows.append({"id": f"sina_{nid}", "time": str(it.get("create_time") or "")[:19],
                     "title": title, "content": text[:1000], "source": "sina"})
    return rows


NEWS_SOURCES: dict[str, dict] = {
    "eastmoney": {"name": "东方财富", "enabled": True},
    "cls":       {"name": "财联社",   "enabled": True},
    "sina":      {"name": "新浪财经", "enabled": True},
    "wallstcn":  {"name": "华尔街见闻", "enabled": False},   # 待接(需签名)
    "ths":       {"name": "同花顺",   "enabled": False},
    "yuncaijing": {"name": "云财经",  "enabled": False},
    "ifeng":     {"name": "凤凰新闻", "enabled": False},
    "jrj":       {"name": "金融界",   "enabled": False},
    "yicai":     {"name": "第一财经", "enabled": False},
}


def _resolve_alert_dir():
    """告警落盘目录(data_dir)。取不到就返回 None, 只记日志不写告警。"""
    try:
        from app.main import app
        return Path(app.state.repo.store.data_dir)
    except Exception:
        try:
            from app.config import settings
            return Path(settings.data_dir)
        except Exception:
            return None


def fetch_all_sources(pages: int = 2) -> pl.DataFrame:
    '聚合全部已启用源的最新快讯'
    rows: list[dict] = []
    failures: list[tuple[str, str, str]] = []      # (源key, 中文名, 原因)

    for name, label, fetch in (
        ("eastmoney", "东方财富", lambda: fetch_recent_news(pages=pages).to_dicts()),
        ("cls", "财联社", _fetch_cls),
        ("sina", "新浪财经", _fetch_sina),
    ):
        try:
            rows.extend(fetch() or [])
        except Exception as e:
            detail = e.detail if isinstance(e, NewsSourceError) else f"{type(e).__name__}: {str(e)[:160]}"
            failures.append((name, label, detail))
            logger.error("新闻源[%s/%s]拉取失败(其余源继续): %s", label, name, detail)

    if failures:
        dd = _resolve_alert_dir()
        if dd is not None:
            try:
                from app.services import alert_store
                alert_store.append_many(dd, [{
                    "ts": int(time.time() * 1000),
                    "rule_id": f"news_source_down:{key}",
                    "source": "news_sync",
                    "news_source": key,
                    "level": "error",
                    "title": f"新闻源「{label}」拉取失败",
                    "message": f"{label}({key}) 已停止供稿: {detail}。其余新闻源不受影响。",
                } for key, label, detail in failures])
            except Exception as e:      # 告警写不进去也不能反过来搞挂新闻同步
                logger.error("新闻源失败告警写入失败: %s", str(e)[:120])

    if not rows:
        return pl.DataFrame()


    merged = news_dedup.merge_same_event(rows)
    if not merged:
        return pl.DataFrame()
    return pl.DataFrame(merged)


_ARCHIVE_NAME = "news.parquet"
_DELTA_NAME = "news_delta.parquet"
_DELTA_COMPACT_ROWS = 20_000   # delta 超此行数触发 compaction(防其无界增长)


def _news_paths(data_dir) -> tuple[Path, Path]:
    nd = Path(data_dir) / "news"
    return nd / _ARCHIVE_NAME, nd / _DELTA_NAME


def _safe_read(p: Path) -> pl.DataFrame:
    if not p.exists():
        return pl.DataFrame()
    try:


        return news_dedup.ensure_merge_columns(pl.read_parquet(p))
    except Exception as e:

        logger.warning("%s 损坏, 备份.corrupt并当空: %s", p.name, e)
        try:
            p.replace(p.with_suffix(".parquet.corrupt"))
        except Exception:
            pass
        return pl.DataFrame()


# 新闻写事务锁(评审R6 #2): sync/compact 的 read-modify-write-delete 必须整体互斥,
# 否则 compact 读旧delta→sync写含新新闻的delta→compact删delta → 新新闻永久丢失。
# RLock: sync 内部 delta>阈值时会调 compact(同线程重入)。
_NEWS_LOCK = threading.RLock()


def _atomic_write(df: pl.DataFrame, out: Path) -> None:
    from app.role import assert_can_write_news
    assert_can_write_news()
    # 唯一 tmp 名(评审R6 #2): 固定 .parquet.tmp 并发写会互相覆盖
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


# 跨批次对表要回看的列(判重只用得上这几列, content 是大头, 一律不取)。
_HISTORY_COLS = ("id", "time", "title", "source", "sources", "source_count")


_MAX_HISTORY_ROWS = 3000


def _scan_recent(p: Path, cutoff: str) -> pl.DataFrame:
    '扫一个 parquet 里 `time >= cutoff` 的行, 只取判重列(谓词下推 + 列裁剪)'
    if not p.exists():
        return pl.DataFrame()
    try:
        lf = pl.scan_parquet(p)
        names = lf.collect_schema().names()
        if "id" not in names or "time" not in names:
            return pl.DataFrame()
        got = lf.filter(pl.col("time") >= cutoff).select(
            [c for c in _HISTORY_COLS if c in names]).collect()
        return news_dedup.ensure_merge_columns(got)
    except Exception as e:
        logger.warning("%s 历史窗口扫描失败, 本轮退回仅同批次判重: %s", p.name, str(e)[:120])
        return pl.DataFrame()


def _recent_rows(df: pl.DataFrame, cutoff: str) -> pl.DataFrame:
    '已在内存里的一帧(delta)取窗口内的行'
    if df.is_empty() or "id" not in df.columns or "time" not in df.columns:
        return pl.DataFrame()
    keep = pl.col("time").cast(pl.Utf8, strict=False) >= cutoff
    ghost = news_dedup.patch_shape(df)
    if ghost is not None:
        keep = keep | ghost
    return df.filter(keep).select([c for c in _HISTORY_COLS if c in df.columns])


def _recent_history(archive: Path, delta_df: pl.DataFrame, cutoff: str | None) -> list[dict]:
    """最近窗口内**已入库**的记录(archive + delta 两处都要看)。archive 在前 ⇒
    同 id 时归档值胜出, 与 load_news 同一口径。"""
    if not cutoff:
        return []
    frames = [f for f in (_scan_recent(archive, cutoff), _recent_rows(delta_df, cutoff))
              if not f.is_empty()]
    if not frames:
        return []
    df = frames[0] if len(frames) == 1 else pl.concat(frames, how="diagonal_relaxed")
    df = news_dedup.merge_stored_rows(df)
    if df.height > _MAX_HISTORY_ROWS and "time" in df.columns:
        logger.warning("新闻跨批次对表: 窗口内已入库记录 %d 行超上限 %d, 本轮只比对最近 %d 行"
                       "(可能少合并几条多源重复, 已入库数据不受影响)",
                       df.height, _MAX_HISTORY_ROWS, _MAX_HISTORY_ROWS)
        df = df.sort("time", descending=True, nulls_last=True).head(_MAX_HISTORY_ROWS)
    return df.to_dicts()


def load_news(data_dir) -> pl.DataFrame:
    '读全部新闻(archive + delta 合并去重)'
    archive, delta = _news_paths(data_dir)
    a, d = _safe_read(archive), _safe_read(delta)
    if a.is_empty() and d.is_empty():
        return pl.DataFrame()
    if d.is_empty():
        return news_dedup.merge_stored_rows(a)
    if a.is_empty():
        return news_dedup.merge_stored_rows(d)
    return news_dedup.merge_stored_rows(pl.concat([a, d], how="diagonal_relaxed"))


def compact_news(data_dir) -> int:
    """把 delta 合并进 archive(unique 不删)并清空 delta。启动 + delta 过大时调。

    加法式: 只把 delta 的记录并入 archive, 从不删除 archive 已有记录。返回合并后总行数。
    """
    with _NEWS_LOCK:   # 与 sync 互斥: 读delta→写archive→删delta 整体原子(评审R6 #2)
        archive, delta = _news_paths(data_dir)
        d = _safe_read(delta)
        if d.is_empty():
            return _safe_read(archive).height
        merged = load_news(data_dir)   # archive+delta 去重
        if merged.is_empty():
            return 0
        archive.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(merged.sort("time", descending=True, nulls_last=True), archive)
        try:
            delta.unlink(missing_ok=True)   # delta 已并入 archive, 安全删除
        except OSError:
            pass
        logger.info("新闻 compaction: 合并 %d 行 → %s", merged.height, archive.name)
        return merged.height


def sync_news(data_dir, rows: list[dict] | None = None) -> int:
    '拉取(多源)累积进 delta(仅重写小 delta, 不动 21万行 archive)'
    df = pl.DataFrame(rows) if rows is not None else fetch_all_sources()
    if df.is_empty():
        return 0
    # rows= 注入路径不过 fetch_all_sources, 这里补齐 sources/source_count, 保证
    # 写进 delta 的 schema 与正常路径一致(否则 concat 出 null 列)。
    df = news_dedup.ensure_merge_columns(df)
    with _NEWS_LOCK:   # 与 compact 互斥(评审R6 #2)
        archive, delta = _news_paths(data_dir)
        delta.parent.mkdir(parents=True, exist_ok=True)


        old_delta = _safe_read(delta)
        cand = df.to_dicts()
        fresh, patches = news_dedup.match_history(
            cand, _recent_history(archive, old_delta, news_dedup.history_cutoff(cand)))
        if not fresh and not patches:
            return old_delta.height     # 全是已入库记录的原样重复 → 一个字节都不必写
        frames = [pl.DataFrame(x) for x in (fresh, patches) if x]
        out = frames[0] if len(frames) == 1 else pl.concat(frames, how="diagonal_relaxed")
        # 修正记录只带 3 列; 用本批次的 schema 补齐成 null, 让 delta 的列**永远不变** ——
        # 直接 scan_parquet(delta) 的读者(intraday_signal._load_pending_news)遇到少列会
        # 整个文件读不出来, 那是"当日新闻漏分析"级别的静默故障。
        missing = [c for c in df.columns if c not in out.columns]
        if missing:
            out = out.with_columns([pl.lit(None, dtype=df.schema[c]).alias(c) for c in missing])
            out = out.select([*df.columns, *(c for c in out.columns if c not in df.columns)])
        df = news_dedup.ensure_merge_columns(out)
        if not old_delta.is_empty():
            df = pl.concat([old_delta, df], how="diagonal_relaxed")


        df = news_dedup.merge_stored_rows(df, drop_orphan_patches=False)
        # 只写小 delta(不读/不写 21万行 archive) —— 增量化核心收益
        _atomic_write(df.sort("time", descending=True, nulls_last=True), delta)
        # delta 过大 → compaction(把它并回 archive 并清空), 防无界增长
        if df.height >= _DELTA_COMPACT_ROWS:
            return compact_news(data_dir)

        logger.info("新闻同步完成: delta %d 行 → %s", df.height, delta.name)
        return df.height
