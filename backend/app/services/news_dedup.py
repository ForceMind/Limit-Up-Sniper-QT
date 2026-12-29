'新闻多源去重合并'
from __future__ import annotations

import bisect
import logging
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher

import polars as pl

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 调参常量(具名, 不许散落成魔法数字)
# ---------------------------------------------------------------------------


MERGE_WINDOW_SECONDS = 1800


MERGE_SIMILARITY_THRESHOLD = 0.75


MERGE_MAX_COMPARE_CHARS = 200

# `sources` 列的拼接分隔符 —— 沿用本库 codes/names 的既有惯例(逗号拼接字符串),
# 而不是 parquet 里塞 list 列(旧读者/旧文件对不上)。源 key 本身不含逗号。
SOURCES_SEP = ","

# ---------------------------------------------------------------------------
# 标题归一化
# ---------------------------------------------------------------------------


_DATELINE_RE = re.compile(r"^[一-龥]{2,8}\d{1,2}月\d{1,2}日[电讯][，,：:\s]*")


_COLUMN_TAG_RE = re.compile(r"^[【\[]([^】\]]{1,8})[】\]][\s：:]*")

# 标点/空白: `\w` 在 Python 的 str 正则里已包含中日韩文字, 所以取反即"非文字字符"。
_NON_WORD_RE = re.compile(r"[^\w]+")

_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S")


def normalize_title(title: str) -> str:
    '标题归一化: 去媒体电头/栏目标签 → 去标点空白 → 小写'
    s = unicodedata.normalize("NFKC", str(title or "")).strip()
    for _ in range(3):
        stripped = _COLUMN_TAG_RE.sub("", _DATELINE_RE.sub("", s)).strip()
        if not stripped or stripped == s:
            break
        s = stripped
    return _NON_WORD_RE.sub("", s).lower()[:MERGE_MAX_COMPARE_CHARS]


def _parse_ts(value) -> float | None:
    """新闻时间 → epoch 秒。解析不了返回 None(该行**不参与合并**, fail-closed:
    时间未知就无法判断窗口, 宁可留两行, 不许无窗口地乱合)。"""
    text = str(value or "").strip()[:19]
    if not text:
        return None
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return None


def title_similarity(a: str, b: str) -> float:
    '两个**已归一化**标题的字符级相似度'
    if not a or not b:
        return 0.0
    m = SequenceMatcher(None, a, b)
    if m.real_quick_ratio() < MERGE_SIMILARITY_THRESHOLD:
        return 0.0
    if m.quick_ratio() < MERGE_SIMILARITY_THRESHOLD:
        return 0.0
    return m.ratio()


def _sources_of(row: dict) -> list[str]:
    """行上已有的源清单(允许上游喂进来的行已经带 sources), 缺省=自己的 source。"""
    raw = row.get("sources")
    if isinstance(raw, (list, tuple)):
        got = [str(s).strip() for s in raw if str(s).strip()]
    else:
        got = [s.strip() for s in str(raw or "").split(SOURCES_SEP) if s.strip()]
    if not got:
        src = str(row.get("source") or "").strip()
        got = [src] if src else []
    seen: set[str] = set()
    return [s for s in got if not (s in seen or seen.add(s))]


def merge_same_event(rows: list[dict]) -> list[dict]:
    '同事件合并'
    if not rows:
        return []

    entries: list[dict] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(rows):
        nid = str(row.get("id") or "")
        if nid and nid in seen_ids:
            continue
        if nid:
            seen_ids.add(nid)
        out = dict(row)
        srcs = _sources_of(out)
        out["sources"] = SOURCES_SEP.join(srcs)
        out["source_count"] = max(1, len(srcs))
        entries.append({
            "idx": idx, "row": out, "srcs": srcs,
            "ts": _parse_ts(row.get("time")),
            "norm": normalize_title(row.get("title")),
        })

    # 时间/标题任一缺失 → 不参与合并(fail-closed), 直接原样输出。
    mergeable = [e for e in entries if e["ts"] is not None and e["norm"]]
    mergeable.sort(key=lambda e: (e["ts"], e["idx"]))

    primaries: list[dict] = []   # 已接受的主记录, 按 ts 升序
    dropped: set[int] = set()    # 被合并掉的 entry idx
    merged_pairs = 0
    start = 0
    for e in mergeable:
        # 窗口左沿右移: 早于 ts-窗口 的主记录不再是候选
        while start < len(primaries) and e["ts"] - primaries[start]["ts"] > MERGE_WINDOW_SECONDS:
            start += 1
        best, best_score = None, 0.0
        for cand in primaries[start:]:
            # 跨源才合并: 主记录已含这个源 → 是同源滚动更新, 不是重复报道
            if any(s in cand["srcs"] for s in e["srcs"]):
                continue
            score = title_similarity(cand["norm"], e["norm"])
            if score >= MERGE_SIMILARITY_THRESHOLD and score > best_score:
                best, best_score = cand, score
        if best is None:
            primaries.append(e)
            continue
        for s in e["srcs"]:
            if s not in best["srcs"]:
                best["srcs"].append(s)
        best["row"]["sources"] = SOURCES_SEP.join(best["srcs"])
        best["row"]["source_count"] = len(best["srcs"])
        dropped.add(e["idx"])
        merged_pairs += 1

    if merged_pairs:
        logger.info("新闻同事件合并: %d 条 → %d 条(合并掉 %d 条多源重复)",
                    len(entries), len(entries) - merged_pairs, merged_pairs)
    return [e["row"] for e in entries if e["idx"] not in dropped]


# ---------------------------------------------------------------------------
# 跨批次(跨 tick)对表 —— 与"最近已入库记录"比, 判据函数与同批次完全同一套
# ---------------------------------------------------------------------------

def history_cutoff(rows: list[dict]) -> str | None:
    '本批次要回看多久的历史 → `"YYYY-MM-DD HH:MM:SS"` 字符串下界(给谓词下推用)'
    stamps = [t for t in (_parse_ts(r.get("time")) for r in rows) if t is not None]
    if not stamps:
        return None
    return datetime.fromtimestamp(min(stamps) - MERGE_WINDOW_SECONDS).strftime(
        "%Y-%m-%d %H:%M:%S")


def _history_entry(row: dict) -> dict:
    srcs = _sources_of(row)
    return {"id": str(row.get("id") or ""), "srcs": srcs, "stored": tuple(srcs),
            "ts": _parse_ts(row.get("time")), "norm": normalize_title(row.get("title"))}


def _best_history_match(hist: list[dict], hist_ts: list[float], cand: dict) -> dict | None:
    """在按 ts 升序排好的历史里找最像的一条。判据与 `merge_same_event` 逐字相同:
    时间窗口(这里是双侧 |Δt|≤窗口, 因为候选不一定晚于老记录)+ 跨源 + 相似度阈值。"""
    lo = bisect.bisect_left(hist_ts, cand["ts"] - MERGE_WINDOW_SECONDS)
    hi = bisect.bisect_right(hist_ts, cand["ts"] + MERGE_WINDOW_SECONDS)
    best, best_score = None, 0.0
    for e in hist[lo:hi]:
        # 跨源才合并: 老记录已含这个源 → 同源滚动更新, 不是重复报道(同 merge_same_event)
        if any(s in e["srcs"] for s in cand["srcs"]):
            continue
        score = title_similarity(e["norm"], cand["norm"])
        if score >= MERGE_SIMILARITY_THRESHOLD and score > best_score:
            best, best_score = e, score
    return best


def match_history(rows: list[dict], history: list[dict]) -> tuple[list[dict], list[dict]]:
    '把本批次的主记录与**最近窗口内已入库**的记录对表'
    if not rows or not history:
        return list(rows), []

    by_id: dict[str, dict] = {}
    hist: list[dict] = []
    for h in history:
        e = _history_entry(h)
        if not e["id"] or e["id"] in by_id:
            continue
        by_id[e["id"]] = e
        if e["ts"] is not None and e["norm"]:
            hist.append(e)
    hist.sort(key=lambda e: e["ts"])
    hist_ts = [e["ts"] for e in hist]

    cands = [{"idx": i, "id": str(r.get("id") or ""), "srcs": _sources_of(r),
              "ts": _parse_ts(r.get("time")), "norm": normalize_title(r.get("title"))}
             for i, r in enumerate(rows)]
    keep = [True] * len(rows)
    # 按时间序处理: 同批次里靠后的候选能看到前面刚并进老记录的源(三源分三轮的累加)
    for c in sorted(cands, key=lambda c: (c["ts"] is None, c["ts"] or 0.0, c["idx"])):
        base = by_id.get(c["id"]) if c["id"] else None
        if base is None:
            # 时间/标题任一缺失 → 不参与跨批次合并(fail-closed, 同 merge_same_event)
            if c["ts"] is None or not c["norm"] or not hist:
                continue
            base = _best_history_match(hist, hist_ts, c)
        if base is None:
            continue
        for s in c["srcs"]:
            if s not in base["srcs"]:
                base["srcs"].append(s)
        keep[c["idx"]] = False

    patches = [{"id": e["id"], "sources": SOURCES_SEP.join(e["srcs"]),
                "source_count": len(e["srcs"])}
               for e in by_id.values() if tuple(e["srcs"]) != e["stored"]]
    fresh = [r for i, r in enumerate(rows) if keep[i]]
    if patches or len(fresh) != len(rows):
        logger.info("新闻跨批次对表: %d 条候选 → 新增 %d 条, 修正已入库记录 %d 条",
                    len(rows), len(fresh), len(patches))
    return fresh, patches


# ---------------------------------------------------------------------------
# 存储层的**字段级**合并 —— 只有这两列并集, 其余一律"第一条赢"
# ---------------------------------------------------------------------------

# 修正记录的形状: 只有 id/sources/source_count, time 与 title 都没有(diagonal concat
# 后是 null)。真新闻行两个抓取器都保证 title 非空、time 必带, 不会长成这样。
_PATCH_SHAPE_COLS = ("time", "title")


def _blank(col: str) -> pl.Expr:
    s = pl.col(col).cast(pl.Utf8, strict=False)
    return s.is_null() | (s.str.strip_chars() == "")


def patch_shape(df: pl.DataFrame) -> pl.Expr | None:
    """判"这行是不是修正记录"的表达式(time 与 title 都空)。列不齐时返回 None。"""
    if not all(c in df.columns for c in _PATCH_SHAPE_COLS):
        return None
    return _blank("time") & _blank("title")


def _has_patch_rows(df: pl.DataFrame) -> pl.Expr | None:
    '有修正记录才返回它的形状表达式, 否则 None'
    shape = patch_shape(df)
    if shape is None:
        return None
    if df["time"].null_count() == 0 and df["title"].null_count() == 0:
        return None
    return shape if df.select(shape.any()).item() else None


def merge_stored_rows(df: pl.DataFrame, drop_orphan_patches: bool = True) -> pl.DataFrame:
    '同 id 多行 → 一行'
    if df.is_empty() or "id" not in df.columns:
        return df
    df = ensure_merge_columns(df)
    ghost = _has_patch_rows(df) if drop_orphan_patches else None
    if ghost is not None:
        gids = df.filter(ghost)["id"].unique().to_list()      # 修正记录很少, 只在它们里找孤儿
        based = set(df.filter(~ghost & pl.col("id").is_in(gids))["id"].to_list())
        orphans = [i for i in gids if i not in based]
        if orphans:
            df = df.filter(~pl.col("id").is_in(orphans))
    if df.height == df["id"].n_unique():
        return df       # 无同 id 冲突: 并集等于原值, 不必付 group_by 的钱
    union = (df.select("id", "sources")
               .with_columns(pl.col("sources").str.split(SOURCES_SEP).alias("_s"))
               .explode("_s")
               .with_columns(pl.col("_s").str.strip_chars())
               .filter(pl.col("_s") != "")
               .group_by("id", maintain_order=True)
               .agg(pl.col("_s").unique(maintain_order=True).alias("_srcs")))
    return (df.unique(["id"], keep="first", maintain_order=True)
              .join(union, on="id", how="left")
              .with_columns(
                  pl.when(pl.col("_srcs").list.len() > 0)
                    .then(pl.col("_srcs").list.join(SOURCES_SEP))
                    .otherwise(pl.col("sources")).alias("sources"),
                  pl.col("_srcs").list.len().cast(pl.Int64)
                    .clip(lower_bound=1).fill_null(1).alias("source_count"))
              .drop("_srcs"))


def ensure_merge_columns(df: pl.DataFrame) -> pl.DataFrame:
    '给缺列的**旧 parquet** 补上 sources/source_count(缺省 1 / 自己的 source)'
    if df.is_empty() or not df.columns:
        return df
    src = pl.col("source").cast(pl.Utf8) if "source" in df.columns else pl.lit("", dtype=pl.Utf8)
    if "sources" in df.columns:
        cur = pl.col("sources").cast(pl.Utf8)
        df = df.with_columns(
            pl.when(cur.is_null() | (cur.str.strip_chars() == "")).then(src).otherwise(cur)
            .fill_null("").alias("sources"))
    else:
        df = df.with_columns(src.fill_null("").alias("sources"))
    if "source_count" in df.columns:
        df = df.with_columns(
            pl.col("source_count").cast(pl.Int64, strict=False).fill_null(1)
            .clip(lower_bound=1).alias("source_count"))
    else:
        df = df.with_columns(pl.lit(1, dtype=pl.Int64).alias("source_count"))
    return df


def split_sources(value, fallback: str = "") -> list[str]:
    """`sources` 字符串 → list[str](接口透传用)。空则退回单一 source。"""
    got = _sources_of({"sources": value, "source": fallback})
    return got
