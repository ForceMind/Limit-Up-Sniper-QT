'模型决策审计流水(决策透视页数据源)'
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

_LOCK = threading.Lock()


_ROTATE_BYTES = int(os.getenv("DECISION_LOG_ROTATE_MB", "32")) * (1 << 20)
_ARCHIVE_DIR = "decision_log"


_CN_TZ = timezone(timedelta(hours=8))


def _to_cn(ts: str) -> str:
    '把带时区的 ISO 时间归一到北京时间'
    if not ts:
        return ts
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    if dt.tzinfo is None:
        return ts
    return dt.astimezone(_CN_TZ).isoformat(timespec="seconds")


def _path(data_dir) -> Path:
    return Path(data_dir) / "decision_log.jsonl"


def _archive_dir(data_dir) -> Path:
    return Path(data_dir) / _ARCHIVE_DIR


def log_files(data_dir) -> list[Path]:
    """全部决策日志文件, **旧→新**排序(归档在前, 活跃文件在最后)。

    归档文件名带日期时间戳, 字典序即时间序。
    """
    files = []
    d = _archive_dir(data_dir)
    if d.is_dir():
        files.extend(sorted(d.glob("decisions-*.jsonl")))
    active = _path(data_dir)
    if active.exists():
        files.append(active)
    return files


def _last_record_day(p: Path) -> str:
    """活跃文件里最后一条记录的北京时间日期(YYYY-MM-DD)。取不到返回空串。

    只读文件尾 8KB —— 判"是否日切"不值得扫全文件。
    """
    try:
        size = p.stat().st_size
        if not size:
            return ""
        with p.open("rb") as f:
            f.seek(max(0, size - 8192))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    for ln in reversed(tail.splitlines()):
        try:
            r = json.loads(ln)
        except ValueError:
            continue        # 尾部第一行可能被切开, 往前找
        return _to_cn(str(r.get("ts", "")))[:10]
    return ""


def _maybe_rotate(data_dir, today: str) -> None:
    """活跃文件超阈值且**已跨日** → 滚存归档。必须在 `_LOCK` 内调用。

    只在日切点滚存的理由见模块头(dedup_key 同日不跨文件)。
    """
    if _ROTATE_BYTES <= 0:
        return
    active = _path(data_dir)
    try:
        if not active.exists() or active.stat().st_size < _ROTATE_BYTES:
            return
        last_day = _last_record_day(active)
        if not last_day or last_day >= today:
            return          # 还没跨日: 宁可让文件再大一点, 也不劈开同一天
        d = _archive_dir(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(_CN_TZ).strftime("%Y%m%d-%H%M%S")
        active.rename(d / f"decisions-{last_day.replace('-', '')}-{stamp}.jsonl")
    except OSError:
        return              # 滚存失败不能影响写入(审计尽力而为)


def log_decision(data_dir, rec: dict) -> str:
    '追加一条决策记录, 返回记录 id'
    from app.role import assert_can_write_decision_log
    assert_can_write_decision_log()
    rid = uuid4().hex[:12]
    ts = datetime.now(_CN_TZ).isoformat(timespec="seconds")
    rec = {"id": rid, "ts": ts, **rec}
    try:
        with _LOCK:
            _maybe_rotate(data_dir, ts[:10])
            with _path(data_dir).open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass   # 审计尽力而为, 不阻断交易
    return rid


def _iter_records(p: Path):

    if not p.exists():
        return
    seen: dict[str, int] = {}
    rows: list[dict] = []
    try:
        with p.open(encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                key = r.get("dedup_key")
                if key:
                    if key in seen:
                        rows[seen[key]] = r
                    else:
                        seen[key] = len(rows)
                        rows.append(r)
                else:
                    rows.append(r)
    except OSError:
        return
    yield from rows


# -- 按文件聚合缓存 ---------------------------------------------------------
# 归档文件不再变化 → 每进程只算一次; 活跃文件按 (mtime_ns, size) 失效重算。
_AGG_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}
_AGG_LOCK = threading.Lock()


def _sidecar_load(p: Path, key: tuple[int, int]) -> dict | None:
    '读归档的伴生聚合文件(`<归档>.agg.json`)'
    sc = p.with_suffix(p.suffix + ".agg.json")
    try:
        obj = json.loads(sc.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if tuple(obj.get("src_key") or ()) != key:
        return None
    return {"n": obj["n"], "models": obj["models"], "grid": obj["grid"]}


def _sidecar_save(p: Path, key: tuple[int, int], agg: dict) -> None:
    try:
        from app.services.atomic_io import atomic_write_text
        atomic_write_text(p.with_suffix(p.suffix + ".agg.json"),
                          json.dumps({"src_key": list(key), **agg}, ensure_ascii=False))
    except Exception:
        pass        # 伴生文件是加速器不是真源, 写不成就下次再算


def _file_agg(p: Path, *, archived: bool = False) -> dict:
    '单文件聚合: {n, models:{mid:{model_name,n,last_date}}, grid:{date:{mid:{dec:n}}}}'
    try:
        st = p.stat()
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {"n": 0, "models": {}, "grid": {}}
    sp = str(p)
    with _AGG_LOCK:
        hit = _AGG_CACHE.get(sp)
        if hit and hit[0] == key:
            return hit[1]
    if archived:
        cached = _sidecar_load(p, key)
        if cached is not None:
            with _AGG_LOCK:
                _AGG_CACHE[sp] = (key, cached)
            return cached

    models: dict[str, dict] = {}
    grid: dict[str, dict[str, dict[str, int]]] = {}
    n = 0
    for r in _iter_records(p):
        n += 1
        mid = str(r.get("model_id") or "unknown")
        day = _to_cn(str(r.get("ts", "")))[:10]
        e = models.setdefault(mid, {"model_id": mid, "model_name": "", "n": 0,
                                    "last_date": "", "model_kind": ""})
        e["n"] += 1
        if r.get("model_name"):
            e["model_name"] = str(r["model_name"])      # 改过名的以最后一条为准
        if r.get("model_kind"):
            e["model_kind"] = str(r["model_kind"])
        if day > e["last_date"]:
            e["last_date"] = day
        if day:
            cell = grid.setdefault(day, {}).setdefault(mid, {})
            dec = str(r.get("decision") or "unknown")
            cell[dec] = cell.get(dec, 0) + 1
    agg = {"n": n, "models": models, "grid": grid}
    with _AGG_LOCK:
        _AGG_CACHE[sp] = (key, agg)
    if archived:
        _sidecar_save(p, key, agg)
    return agg


def _merged_agg(data_dir) -> dict:
    """全部文件的聚合并集(旧→新合并, 后者覆盖模型名等"最后一条为准"的字段)。"""
    models: dict[str, dict] = {}
    grid: dict[str, dict[str, dict[str, int]]] = {}
    files = log_files(data_dir)
    active = _path(data_dir)
    for p in files:
        a = _file_agg(p, archived=(p != active))
        for mid, e in a["models"].items():
            cur = models.setdefault(mid, {"model_id": mid, "model_name": "", "n": 0,
                                          "last_date": "", "model_kind": ""})
            cur["n"] += e["n"]
            if e["model_name"]:
                cur["model_name"] = e["model_name"]
            if e["model_kind"]:
                cur["model_kind"] = e["model_kind"]
            if e["last_date"] > cur["last_date"]:
                cur["last_date"] = e["last_date"]
        for day, per_model in a["grid"].items():
            gday = grid.setdefault(day, {})
            for mid, decs in per_model.items():
                cell = gday.setdefault(mid, {})
                for dec, c in decs.items():
                    cell[dec] = cell.get(dec, 0) + c
    return {"models": models, "grid": grid}


def list_decision_models(data_dir) -> list[dict]:
    '有决策记录的模型 [{model_id, model_name, n, last_date}](按最近活跃排序)'
    out = [{"model_id": e["model_id"], "model_name": e["model_name"],
            "n": e["n"], "last_date": e["last_date"]}
           for mid, e in _merged_agg(data_dir)["models"].items() if mid and mid != "unknown"]
    return sorted(out, key=lambda x: (x["last_date"], x["n"]), reverse=True)


def list_decision_dates(data_dir, model_id: str = "") -> list[str]:
    '该模型有决策记录的日期列表(升序, 北京时间口径), 供「模型打分」页的日期选择器用'
    grid = _merged_agg(data_dir)["grid"]
    if not model_id:
        return sorted(grid)
    return sorted(d for d, per_model in grid.items() if model_id in per_model)


def read_decisions(data_dir, limit: int = 100, offset: int = 0,
                   date: str = "", model_id: str = "", decision: str = "") -> dict:
    '倒序分页读取'
    # total 从聚合缓存算(不读行); 只有本页的行才真的读文件, 且**从最新文件往回读、
    # 凑够就停** —— 老归档不会被翻。
    grid = _merged_agg(data_dir)["grid"]
    total = 0
    for d, per_model in grid.items():
        if date and d != date:
            continue
        for mid, decs in per_model.items():
            if model_id and mid != model_id:
                continue
            total += sum(c for dec, c in decs.items() if not decision or dec == decision)

    def _match(r: dict) -> bool:
        if date and not str(r.get("ts", "")).startswith(date):
            return False
        if model_id and r.get("model_id") != model_id:
            return False
        return not (decision and r.get("decision") != decision)

    need = offset + limit
    rows: list[dict] = []
    for p in reversed(log_files(data_dir)):
        if len(rows) >= need:
            break
        chunk = []
        for r in _iter_records(p):
            r["ts"] = _to_cn(str(r.get("ts", "")))     # 先归一, 再按日期筛
            if _match(r):
                chunk.append(r)
        rows.extend(reversed(chunk))                   # 文件内倒序, 文件间新→旧
    return {"items": rows[offset:offset + limit], "total": total}


def get_decision(data_dir, rec_id: str) -> dict | None:
    """按 id 取单笔。从**最新文件往回**找 —— 单笔解剖关心的基本都是近期记录。"""
    for p in reversed(log_files(data_dir)):
        try:
            with p.open(encoding="utf-8") as f:
                for ln in f:
                    if rec_id in ln:          # 快筛
                        try:
                            r = json.loads(ln)
                        except ValueError:
                            continue
                        if r.get("id") == rec_id:
                            r["ts"] = _to_cn(str(r.get("ts", "")))   # 单笔解剖同样归一
                            return r
        except OSError:
            continue
    return None


def daily_stats(data_dir, days: int = 30) -> dict:

    # date -> model_id -> {decision值: n}: 全部来自按文件缓存的聚合(不逐行读)
    # —— 趋势图只要计数, 不需要记录本体。
    merged = _merged_agg(data_dir)
    grid = merged["grid"]
    names = {mid: (e["model_name"] or mid, e["model_kind"])
             for mid, e in merged["models"].items()}

    day_list = sorted(grid)[-days:]
    out_models = []
    for mid, (name, kind) in sorted(names.items(), key=lambda x: x[1][0]):
        decisions_seen: set[str] = set()
        for d in day_list:
            decisions_seen |= set((grid.get(d, {}).get(mid) or {}).keys())
        by_decision: dict[str, list[int]] = {dec: [] for dec in sorted(decisions_seen)}
        total: list[int] = []
        for d in day_list:
            cell = grid.get(d, {}).get(mid) or {}
            total.append(sum(cell.values()))
            for dec in by_decision:
                by_decision[dec].append(cell.get(dec, 0))
        if sum(total) > 0:      # 该窗口内没决策的模型不占图例
            out_models.append({"model_id": mid, "name": name, "kind": kind,
                               "total": total, "by_decision": by_decision})
    return {"days": day_list, "models": out_models}
