from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

# A股一律北京时间(同 decision_log._CN_TZ): "当日是否已运作"按北京时间的今天判,
# 用 UTC 的话 0~8 点会算到前一天。
_CN_TZ = timezone(timedelta(hours=8))


_DECISION_TAIL_BYTES = 16 << 20


_ACTED = frozenset({"bought", "sold", "hold"})
_SKIP_REASON_KEYS = 30
_REASON_KEY_LEN = 80


def _read_json(path: Path):
    '只读地读一个 JSON 文件'
    if not path.exists():
        return None, True
    try:
        return json.loads(path.read_text(encoding="utf-8")), True
    except Exception as e:
        logger.debug("只读查询面: %s 解析失败(不隔离不改写): %s", path.name, e)
        return None, False


def _account_state(data_dir, model_id: str):
    """模型模拟盘账户原始状态。读法与 `live_metrics.compute` 一致(直接读 JSON)。"""
    return _read_json(Path(data_dir) / "paper" / f"model_{model_id}.json")


def _positions(state: dict | None, last_prices: dict[str, float]) -> list[dict]:
    '当前持仓明细'
    out = []
    for code, pos in ((state or {}).get("positions") or {}).items():
        if not isinstance(pos, dict):
            continue
        out.append({
            "code": code,
            "name": str(pos.get("name") or ""),
            "qty": int(pos.get("qty") or 0),
            "available_qty": int(pos.get("available_qty") or 0),
            "cost_amount": round(float(pos.get("cost_amount") or 0), 2),
            "entry_date": str(pos.get("entry_date") or ""),
            "last_price": last_prices.get(code),
        })
    return sorted(out, key=lambda p: p["code"])


def _equity_rows(data_dir, model_id: str) -> list[dict]:
    """逐日权益快照(纯读)。**一个模型只读一次** —— 权益摘要与平均暴露都要用它。"""
    from app.services.equity_snapshot import load as _load_eq
    try:
        return _load_eq(data_dir, f"model_{model_id}")
    except Exception as e:
        logger.debug("只读查询面: 权益曲线读取失败 %s: %s", model_id, e)
        return []


def _equity(rows: list[dict], points: int, detail: bool) -> dict:
    '权益曲线摘要(+明细模式下的最近 N 点)'
    out = {
        "points": len(rows),
        "first_date": str(rows[0].get("date")) if rows else "",
        "first_total": rows[0].get("total") if rows else None,
        "last_date": str(rows[-1].get("date")) if rows else "",
        "last_total": rows[-1].get("total") if rows else None,


        "cost_fallback_days": sum(1 for r in rows if r.get("valuation") == "cost_fallback"),
    }
    if detail:
        # 取**最近** N 点(尾部): 关心的永远是近期, 而且起点已经在 first_date 里了
        out["curve"] = [{"date": str(r.get("date")), "total": r.get("total")}
                        for r in rows[-points:]] if points > 0 else []
    return out


def _empty_decisions(detail: bool) -> dict:
    d = {"total": 0, "by_decision": {}, "skip_reasons": {}}
    if detail:
        d["recent"] = []
    return d


def _scan_decisions(data_dir, model_ids: set[str], keep: int, detail: bool) -> tuple[dict, dict]:
    '**一趟**扫完 decision_log.jsonl, 聚合出每个模型的决策计数 / skip 原因 / 最近 N 条'
    from app.services import decision_log

    files = decision_log.log_files(data_dir)
    # records_matched = 落在本次选中模型上的记录数(不是文件总行数) —— 别把它当全量口径
    meta = {"file_exists": bool(files), "records_matched": 0, "tail_truncated": False,
            "bytes_scanned": 0, "files_scanned": 0, "files_total": len(files)}
    agg: dict[str, dict] = {}
    if not files:
        return agg, meta

    # 从最新文件往回扫, 累计字节到预算为止。日志已按日切滚存(见 decision_log),
    # 所以"少扫的"是完整的老归档, 不再是被砍掉半截的字节流。
    picked: list[Path] = []
    budget = _DECISION_TAIL_BYTES
    for p in reversed(files):
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if picked and size > budget:
            meta["tail_truncated"] = True     # 还有更老的文件没扫 —— 如实说
            break
        picked.append(p)
        budget -= size
        meta["bytes_scanned"] += size
    meta["files_scanned"] = len(picked)
    if len(picked) < len(files):
        meta["tail_truncated"] = True

    try:
        for p in reversed(picked):            # 旧→新读, 保持 recent 的时间序
            with p.open("r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    try:
                        r = json.loads(ln)
                    except Exception:
                        continue      # 坏行跳过: 一行坏掉不该让整份统计消失
                    mid = str(r.get("model_id") or "")
                    if mid not in model_ids:
                        continue
                    meta["records_matched"] += 1
                    cell = agg.get(mid)
                    if cell is None:
                        cell = agg[mid] = {"total": 0, "by_decision": Counter(),
                                           "skip_reasons": Counter(),
                                           "recent": deque(maxlen=keep) if detail else None}
                    cell["total"] += 1
                    dec = str(r.get("decision") or "")
                    cell["by_decision"][dec] += 1
                    if dec not in _ACTED:
                        cell["skip_reasons"][str(r.get("reason") or "")[:_REASON_KEY_LEN]] += 1
                    if cell["recent"] is not None:
                        cell["recent"].append(r)
    except OSError as e:
        logger.debug("只读查询面: 决策日志读取失败: %s", e)
        return agg, meta
    out = {}
    for mid, cell in agg.items():
        d = {"total": cell["total"], "by_decision": dict(cell["by_decision"]),
             "skip_reasons": dict(cell["skip_reasons"].most_common(_SKIP_REASON_KEYS))}
        if detail:
            d["recent"] = list(cell["recent"])[::-1]      # 最近的在前(同决策流水页)
        out[mid] = d
    return out, meta


_LEGACY_ARTIFACT_NOTE = (
    "legacy_global_file 仅用于兼容尚未绑定 digest 的本地历史模型。"
    "全局文件可能被覆盖，请核对 by_model 中的实际权重引用。")


def _legacy_artifact_files(data_dir) -> dict:
    '遗留全局产物文件的 mtime + sha256 + 字节'
    from app.services.model_artifacts import _ALLOWED_ARTIFACT_NAMES, _digest
    out = {}
    for name in sorted(_ALLOWED_ARTIFACT_NAMES):
        p = Path(data_dir) / name
        if not p.exists():
            out[name] = {"exists": False, "bytes": None, "sha256": None,
                         "mtime": None, "mtime_cn": ""}
            continue
        try:
            st = p.stat()
            out[name] = {
                "exists": True, "bytes": st.st_size, "sha256": _digest(p),
                "mtime": st.st_mtime,
                "mtime_cn": datetime.fromtimestamp(st.st_mtime, _CN_TZ)
                                    .isoformat(timespec="seconds"),
            }
        except OSError as e:
            out[name] = {"exists": True, "error": str(e)[:120]}
    return out


def _artifacts(data_dir, models) -> dict:
    '产物段: **各模型自己的 digest** + 产物库概况 + 遗留全局文件 + 迁移进度'
    from app.services import artifact_store
    from app.services import model_artifacts as ma
    by_model: dict[str, list[dict]] = {}
    need = with_digest = on_legacy = 0
    for m in models:
        entries = ma.describe(data_dir, m)
        if not entries:
            continue
        need += 1
        by_model[m.id] = entries
        if all(e.get("source") == "store" for e in entries):
            with_digest += 1
        else:
            on_legacy += 1
    referenced = {sha for m in models
                  for sha in (getattr(m, "artifact_digests", None) or {}).values() if sha}
    scanned = artifact_store.scan(data_dir)
    return {
        "by_model": by_model,
        "store": {
            "dir": f"{artifact_store.ARTIFACTS_DIRNAME}/",
            "count": len(scanned),
            "bytes": sum(int(a.get("bytes") or 0) for a in scanned),
            "referenced": len(referenced),
            # 无引用的产物**只报个数**, 清单走 task=artifact_gc(只列不删)
            "unreferenced": sum(1 for a in scanned
                                if a["sha256"] not in referenced),
        },
        "migration": {
            "models_needing_artifacts": need,
            "with_digest": with_digest,
            "on_legacy_fallback": on_legacy,
            "complete": on_legacy == 0,
        },
        "legacy_global_file": _legacy_artifact_files(data_dir),
        "legacy_note": _LEGACY_ARTIFACT_NOTE,
    }


def _exposure_disclosure(m, state: dict | None, last_prices: dict[str, float],
                         regime: dict) -> dict:

    from app.services.quant_models import is_external_rebalance_model
    try:
        if not is_external_rebalance_model(m):
            return {"available": False,
                    "reason": "非 NN 组合(external_rebalance)模型, 不受趋势择时新开仓闸约束"}
    except Exception as e:      # 畸形 genome: 判别不出就说判别不出, 不猜
        logger.debug("只读查询面: 暴露披露判别失败 %s: %s", getattr(m, "id", "?"), e)
        return {"available": False, "reason": f"模型类型判别失败, 不猜: {str(e)[:80]}"}
    gate = (regime or {}).get("nn_gate") or {}
    exposure = gate.get("exposure")
    status = str(gate.get("data_status") or "unknown")
    reason = ""
    if not isinstance(exposure, (int, float)) or isinstance(exposure, bool):


        exposure = None
        reason = (f"趋势择时闸值取不到(nn_gate.data_status={status}), "
                  f"不兜底填值")
    from app.services import exposure_disclosure as xd
    try:
        return xd.build_for_model(m, state=state, prices=last_prices,
                                  exposure=exposure, exposure_reason=reason,
                                  gate_status=status)
    except Exception as e:      # 单模型算不出来不该让整份报告 500
        logger.debug("只读查询面: 暴露披露失败 %s: %s", getattr(m, "id", "?"), e)
        return {"available": False, "reason": f"暴露披露计算失败: {str(e)[:100]}"}


def _training(m) -> dict:

    mt = m.metrics
    w = m.window or {}
    return {"sharpe": mt.sharpe, "n_trials": mt.n_trials,
            "dsr": mt.dsr, "dsr_significant": mt.dsr_significant,
            "dsr_evaluated": mt.dsr_evaluated,
            "pbo": mt.pbo, "pbo_overfit": mt.pbo_overfit,
            "data_start": str(w.get("start") or ""), "data_end": str(w.get("end") or "")}


# ---------------------------------------------------------------------------
# 市场基准(补1) —— "模型 -7%" 是跑赢还是跑输, 没有这个就是个孤零零的数
# ---------------------------------------------------------------------------


_SYM6_SQL = "split_part(symbol, '.', 1)"
# CAST AS DOUBLE: 不加的话 DuckDB 把这几个字面量推成 DECIMAL, 与 DOUBLE 的 pct 比较
# 要走隐式转换, 取出来也是 Decimal —— 类型含糊的边界不值得留。
_BOARD_CAP_SQL = (
    "CAST(CASE"
    " WHEN substr(sym6, 1, 1) IN ('8', '4') OR substr(sym6, 1, 3) IN ('920', '430')"
    "      THEN 0.31"                                   # 北交所
    " WHEN substr(sym6, 1, 3) IN ('300', '301', '688', '689') THEN 0.21"
    " ELSE 0.11 END AS DOUBLE)"                         # 沪深主板(含 002/003)
)


_MARKET_SQL = f"""
    WITH k AS (
        SELECT date, symbol, close FROM kline_daily
        WHERE date >= ? AND close > 0
    ),
    chg AS (
        SELECT date,
               close / LAG(close) OVER (PARTITION BY symbol ORDER BY date) - 1 AS pct,
               {_BOARD_CAP_SQL} AS cap
        FROM (SELECT date, symbol, close, {_SYM6_SQL} AS sym6 FROM k)
    )
    SELECT date,
           COUNT(pct)                                        AS n_all,
           COUNT(pct) FILTER (WHERE abs(pct) <= cap)         AS n_kept,
           AVG(pct)   FILTER (WHERE abs(pct) <= cap)         AS ew,
           AVG(pct)                                          AS ew_raw,
           MEDIAN(pct)                                       AS med
    FROM chg
    GROUP BY date ORDER BY date
"""

_MARKET_TTL = 300.0          # 与 market_breadth 同一个 TTL(全市场日线是慢变量)
_MARKET_CACHE_MAX = 8        # 按起始日缓存; 列表模式全部模型共用一个起点, 只会有个位数条目
_market_lock = threading.Lock()
_market_cache: dict[str, tuple[float, list[dict]]] = {}


def _reset_market_cache() -> None:
    """清空进程级行情缓存(测试用: 同一进程内换一整套行情时必须清, 否则读到上一份)。"""
    with _market_lock:
        _market_cache.clear()


def _market_series(repo, start: str) -> tuple[list[dict], str]:
    '全市场逐日截面收益序列(升序), 返回 (series, error)'
    db = getattr(repo, "db", None)
    if db is None:
        return [], "无行情库(repo.db 不可用), 无法计算市场基准"
    now = time.time()
    with _market_lock:
        ent = _market_cache.get(start)
        if ent is not None and now - ent[0] < _MARKET_TTL:
            return ent[1], ""
    try:
        rows = db.execute(_MARKET_SQL, [start]).fetchall()
    except Exception as e:
        logger.warning("市场基准取数失败: %s", e)
        return [], f"行情查询失败: {str(e)[:100]}"
    series = [{"date": str(r[0]), "n_all": int(r[1] or 0), "n_kept": int(r[2] or 0),
               "pct": None if r[3] is None else float(r[3]),
               "pct_raw": None if r[4] is None else float(r[4]),
               "pct_med": None if r[5] is None else float(r[5])}
              for r in rows]
    series, thin = _drop_thin_days(series)
    for r in series:
        r["_thin_dropped"] = thin
    with _market_lock:
        if len(_market_cache) >= _MARKET_CACHE_MAX:
            _market_cache.clear()
        _market_cache[start] = (time.time(), series)
    return series, ""


def _drop_thin_days(series: list[dict]) -> tuple[list[dict], int]:
    '剔除"盘中未收盘"的薄数据日'
    body = [r for r in series if r["n_all"] > 0]
    anchors = [r for r in series if r["n_all"] == 0]
    if not body:
        return series, 0
    floor = max(50, int(max(r["n_all"] for r in body) * 0.3))
    kept = [r for r in body if r["n_all"] >= floor]
    if not kept:                       # 保护: 全被剔除时保留原样
        return series, 0
    dropped = len(body) - len(kept)
    return sorted(anchors + kept, key=lambda r: r["date"]), dropped


def _market_index(series: list[dict]) -> dict:
    '把逐日序列预处理成**前缀积/前缀和**, 让每个模型的窗口是 O(log n) 而不是 O(n)'
    days = [r for r in series if r["pct"] is not None]
    idx: dict = {"all_dates": [r["date"] for r in series],
                 "dates": [r["date"] for r in days],
                 "thin": series[0].get("_thin_dropped", 0) if series else 0}
    for key in ("pct", "pct_raw", "pct_med"):
        cum = [1.0]
        for r in days:
            p = r.get(key)
            cum.append(cum[-1] * (1.0 + (0.0 if p is None else p)))
        idx[key] = cum
    for key, col in (("n_all", "n_all"), ("n_kept", "n_kept")):
        run = [0]
        for r in days:
            run.append(run[-1] + int(r[col]))
        idx[key] = run
    return idx


def _slice(idx: dict, start_after: str, end_at: str) -> tuple[int, int]:
    '(start_after, end_at] 在"参与复利的交易日"上的半开区间 [lo, hi)'
    from bisect import bisect_right
    d = idx["dates"]
    return bisect_right(d, start_after), bisect_right(d, end_at)


def _ret(idx: dict, key: str, lo: int, hi: int) -> float | None:
    """区间逐日复利 = 前缀积之比 - 1。"""
    if hi <= lo:
        return None
    return idx[key][hi] / idx[key][lo] - 1.0


_EXPOSURE_SNAPSHOT_MIN_COVERAGE = 0.8      # 快照覆盖率低于此值就不敢拿它当窗口均值
_LOW_EXPOSURE = 0.5                        # 低于此值时 excess 由现金效应主导, 见 legend

_REPLAY_CAVEAT = (
    "**近似**: 按成交流水回放出来的是**成本基**暴露(持仓成本额/(现金+持仓成本额)), "
    "不是盯市暴露。四条失效场景: "
    "①持仓浮亏时真实盯市暴露**低于**本值 ⇒ 本值**高估**暴露 ⇒ 高估 "
    "exposure_adjusted_excess, 方向上**偏向粉饰模型**(下跌市里正是这个方向); "
    "②口径是**逐日收盘时点**, 日内开平仓看不见(A股T+1下模型路径做不到, 但手工/跟随路径能); "
    "③账户被 reset 过时成交流水已清空, 此时基准窗口本身也会跟着变短, 不会静默出错; "
    "④自校验只对**期末**现金(回放终值 vs 账户 cash, 对不上就报 unavailable), 中途两处"
    "误差互相抵消的情况它抓不到。"
    "要拿到精确值只有一条路: 让权益快照(equity_snapshot, 0.1.278 才上线)攒够窗口覆盖。")


def _replay_trades(state: dict | None) -> tuple[list[tuple[str, float, float]], str]:
    '成交流水 → 每个成交日**收盘后**的 (日期, 现金, 持仓成本额)'
    st = state or {}
    trades = [t for t in (st.get("trades") or []) if isinstance(t, dict)]
    if not trades:
        return [], "该模型无成交流水, 无从还原历史仓位"
    try:
        init = float(st.get("initial_cash") or 0)
        actual = float(st.get("cash") or 0)
    except (TypeError, ValueError):
        return [], "账户的 initial_cash/cash 非数值, 无法还原现金轨迹"
    if init <= 0:
        return [], "账户无 initial_cash, 无法还原现金轨迹"

    cash = init
    book: dict[str, list[float]] = {}          # code -> [qty, cost_amount]
    tl: list[tuple[str, float, float]] = []
    for t in sorted(trades, key=lambda x: str(x.get("date") or "")):
        d = str(t.get("date") or "")[:10]
        code = str(t.get("code") or "")
        side = str(t.get("side") or "")
        if not d or not code:
            return [], "成交流水缺 date/code 字段, 无法还原持仓"
        try:
            qty = int(t.get("qty") or 0)
            amount = float(t.get("amount") or 0)
            fee = float(t.get("fee") or 0)
        except (TypeError, ValueError):
            return [], "成交流水的 qty/amount/fee 非数值, 无法还原持仓"
        cell = book.setdefault(code, [0.0, 0.0])
        if side == "BUY":
            cash -= amount + fee
            cell[0] += qty
            cell[1] += amount + fee
        elif side == "SELL":
            avg = cell[1] / cell[0] if cell[0] else 0.0
            cash += amount - fee
            cell[0] -= qty
            cell[1] -= avg * qty
            if cell[0] <= 0:
                book.pop(code, None)
        else:
            return [], f"未知的成交方向 {side!r}, 无法还原持仓"
        cost = sum(c[1] for c in book.values())
        if tl and tl[-1][0] == d:
            tl[-1] = (d, cash, cost)           # 同日多笔只留收盘后的那个状态
        else:
            tl.append((d, cash, cost))

    tol = max(1.0, init * 1e-4)
    if abs(cash - actual) > tol:
        return [], (f"回放现金 {cash:.2f} 与账户现金 {actual:.2f} 对不上"
                    f"(差 {cash - actual:.2f}, 容差 {tol:.2f}), 流水不足以还原仓位, "
                    f"**不给近似值**")
    return tl, ""


def _exposure(state: dict | None, eq_rows: list[dict], exp_days: list[str],
              win_days: list[str]) -> dict:
    """窗口内平均暴露。两条口径按优先级取: 快照(精确) → 成交回放(近似) → 报算不出来。

    `exp_days` 与 `win_days` 差一天是**刻意**的, 见 `_benchmark` 里的对齐说明。
    """
    out: dict = {"method": "unavailable", "avg_exposure": None, "approximate": False,
                 "days_in_market_pct": None,
                 "window_trading_days": len(win_days), "exposure_days": len(exp_days),
                 "snapshot_days": 0, "snapshot_coverage": 0.0, "snapshot_avg": None,
                 "reason": "", "caveat": ""}
    if not exp_days:
        out["reason"] = "窗口内没有可测暴露的交易日"
        return out

    # ① 快照口径(精确): 逐日盘后盯市, market_value/total 就是"那天有多少钱在市场里"
    by_date = {str(r.get("date")): r for r in eq_rows}
    vals: list[float] = []
    for d in exp_days:
        r = by_date.get(d)
        if not r:
            continue
        try:
            total, mv = float(r.get("total") or 0), float(r.get("market_value") or 0)
        except (TypeError, ValueError):
            continue
        if total > 0:
            vals.append(mv / total)
    out["snapshot_days"] = len(vals)
    out["snapshot_coverage"] = round(len(vals) / len(exp_days), 4)
    if vals:
        out["snapshot_avg"] = round(sum(vals) / len(vals), 6)
    if out["snapshot_coverage"] >= _EXPOSURE_SNAPSHOT_MIN_COVERAGE:
        out.update(method="equity_snapshot", approximate=False,
                   avg_exposure=out["snapshot_avg"],
                   days_in_market_pct=round(sum(1 for v in vals if v > 0) / len(vals), 4),
                   caveat="逐日盘后盯市快照(收盘时点口径), 日内开平仓不计入。")
        return out


    tl, err = _replay_trades(state)
    if err:
        out["reason"] = (f"权益快照只覆盖窗口 {out['snapshot_days']}/{len(exp_days)} 个"
                         f"交易日(低于 {_EXPOSURE_SNAPSHOT_MIN_COVERAGE:.0%} 不足以当"
                         f"窗口均值), 退回成交回放也不成立: {err}")
        return out
    from bisect import bisect_right
    ds = [x[0] for x in tl]
    vals2: list[float] = []
    for d in exp_days:
        i = bisect_right(ds, d)
        if i == 0:
            vals2.append(0.0)                  # 首笔成交之前 = 空仓
            continue
        _, cash, cost = tl[i - 1]
        tot = cash + cost
        vals2.append(cost / tot if tot > 0 else 0.0)
    out.update(method="trade_replay", approximate=True,
               avg_exposure=round(sum(vals2) / len(vals2), 6),
               days_in_market_pct=round(sum(1 for v in vals2 if v > 0) / len(vals2), 4),
               caveat=_REPLAY_CAVEAT)
    return out


# excess 的可解读性三态(+ 基准不可用一态)。释义放顶层一份, 不逐模型复制中文。
_EXCESS_STATUS_LEGEND = {
    "interpretable": ("窗口内平均暴露 ≥50%, excess 大体反映选股能力; 仍应与 "
                      "exposure_adjusted_excess 对照(现金效应再小也不是 0)"),
    "low_exposure": ("窗口内平均暴露 <50% ⇒ **excess 主要是现金效应**: 下跌的市场里"
                     "空着不动就能'跑赢'。请看 model_return(**绝对收益**)与 "
                     "exposure_adjusted_excess, 不要拿 excess 下结论。"),
    "exposure_unknown": ("平均暴露算不出来 ⇒ **excess 不可解读**, 只能看 model_return"
                         "(绝对收益)。此时 exposure_adjusted_excess / cash_effect 一律"
                         "为 null: 拿 0 顶上等于宣称'全程空仓', 拿 1 顶上等于宣称'全程"
                         "满仓', 两个都是编"),
    "unavailable": "基准本身不可用(见 benchmark.reason), 无从谈超额",
}


def _benchmark(idx: dict, series_err: str, lm: dict, state: dict | None,
               eq_rows: list[dict]) -> dict:
    '单模型的同期市场基准 + 超额 + **窗口内平均暴露**'
    out: dict = {"available": False, "reason": "", "market_return": None, "excess": None,
                 "excess_status": "unavailable"}
    if series_err:
        out["reason"] = series_err
        return out
    first = str(lm.get("first_trade") or "")
    if not first:
        out["reason"] = "该模型尚无成交, 没有可对齐的基准窗口"
        return out
    dates = idx["dates"]
    if not dates:
        out["reason"] = "行情库无可用日线数据"
        return out

    lo, hi = _slice(idx, first, dates[-1])
    if hi <= lo:
        out["reason"] = f"首笔成交({first})之后行情库无交易日, 窗口为空"
        return out
    # 锚点 = 窗口首日在**完整**序列里的前一行(基准从它的收盘价起算)。首笔成交早于行情
    # 覆盖时锚点会落在行情起点上 → 窗口被截短, 必须标出来, 否则是拿短窗口冒充全程。
    from bisect import bisect_left
    a = bisect_left(idx["all_dates"], dates[lo])
    anchor = idx["all_dates"][a - 1] if a > 0 else dates[lo]
    last = str(lm.get("last_trade") or "")
    lt_lo, lt_hi = _slice(idx, first, last) if last else (0, 0)

    mkt = _ret(idx, "pct", lo, hi)
    mr = float(lm.get("total_return") or 0.0)


    ex = _exposure(state, eq_rows, [anchor] + dates[lo:hi - 1], dates[lo:hi])
    e = ex["avg_exposure"]
    adj = None if e is None else round(mr - e * mkt, 6)
    excess = round(mr - mkt, 6)
    out.update({
        "available": True,
        "start": anchor,
        "start_clipped": anchor != first,
        "end": dates[hi - 1],
        "trading_days": hi - lo,
        # ⚠️ model_return(绝对收益)排在 excess **之前**是刻意的: 低暴露策略上它才是
        # 那个能下结论的数, excess 只是个需要 exposure 才能解读的中间量。
        "model_return": lm.get("total_return"),
        "market_return": round(mkt, 6),
        "excess": excess,
        "exposure": ex,
        # excess 的拆解(见本段顶部的推导)。e 未知时三项一律 None, 不拿默认值顶。
        "market_return_at_exposure": None if e is None else round(e * mkt, 6),
        "exposure_adjusted_excess": adj,
        "cash_effect": None if adj is None else round(excess - adj, 6),
        "excess_status": ("exposure_unknown" if e is None else
                          "low_exposure" if e < _LOW_EXPOSURE else "interpretable"),
        # 残余偏差的两把量尺(见本段顶部注释): 与正主的差就是"除权跳变+尾部"的量级
        "market_return_untrimmed": round(_ret(idx, "pct_raw", lo, hi), 6),
        "market_return_median": round(_ret(idx, "pct_med", lo, hi), 6),
        "dropped_rows": ((idx["n_all"][hi] - idx["n_all"][lo])
                         - (idx["n_kept"][hi] - idx["n_kept"][lo])),
        "sampled_rows": idx["n_kept"][hi] - idx["n_kept"][lo],
        "thin_days_dropped": idx["thin"],
        # 口径说明在顶层 benchmark_caliber(全局同一套), 不在每个模型里复制 100 份
        "to_last_trade": {
            "end": dates[lt_hi - 1] if lt_hi > lt_lo else "",
            "trading_days": max(0, lt_hi - lt_lo),
            # 只给市场收益不给 excess: 模型在末笔成交那天的权益本查询面拿不到
            # (total_return 是此刻的盯市值), 硬算一个 excess 就是编。
            "market_return": None if lt_hi <= lt_lo else round(
                _ret(idx, "pct", lt_lo, lt_hi), 6),
        },
    })
    return out


# ---------------------------------------------------------------------------
# 市场总闸状态(补2) —— "为什么不交易"的直接答案
# ---------------------------------------------------------------------------


_FLIP_NOTE = ("算不出来, 不编: market_breadth.market_regime 只有'当前'一个入口, 判定阈值"
              "是函数体里的字面量, 没有按日期回算的通道。在本模块重算 = 第二套 regime "
              "口径(本模块明令禁止)。要给出翻转日需先把阈值提成常量并加按日期入口。")


def _market_regime(repo, data_dir) -> dict:
    '两道总闸的当前状态'
    try:
        from app.services.market_state import get_state
        st = get_state(repo, data_dir)
    except Exception as e:
        logger.debug("只读查询面: 市场闸门状态取用失败: %s", e)
        # 取不到就说取不到: open_allowed 必须是 None。把"未知"显示成"正常放行"
        # 正是 market_state 模块头点名禁止的那件事。
        return {"available": False, "reason": str(e)[:120],
                "intraday_gate": {"regime": "unknown", "data_status": "error",
                                  "open_allowed": None},
                "nn_gate": {"data_status": "error"},
                "last_flip_date": None, "last_flip_note": _FLIP_NOTE}
    return {
        "available": True,
        # 原样透传 market_state 的两段, 不改名不重算 —— 改名就是口径分裂的第一步
        **{k: v for k, v in (st or {}).items()},
        "last_flip_date": None,
        "last_flip_note": _FLIP_NOTE,
        "source": "services/market_state.get_state(与 intraday_signal 同一条路径与缓存)",
    }


# ---------------------------------------------------------------------------
# 决策审计接线三态(补3) —— 分清"没接审计"和"接了但零决策"
# ---------------------------------------------------------------------------


_AUDIT_WIRING_EVIDENCE = {
    "intraday_signal": None,
    "bar_nn_server": None,
    "model_runner": False,      # 日线路径: 全文件无 log_decision 调用
}

# 模型 → 执行路径。判别函数用 quant_models 里那两个**集中式**判别符(执行器用的就是
# 它们, 见 quant_models.py:66-107 的注释: 判别散落曾导致盘中 auto-trade 从不触发),
# 所以这里的归类与实际跑哪条路径必然一致。
_AUDIT_PATHS = {
    "intraday_signal": ("intraday_signal.poll_once", ""),
    "bar_nn_server": ("bar_nn_server.run_daily_scoring", ""),
    "model_runner": ("model_runner.run_all_listed", ""),
}


def _audit_wiring(m) -> dict:
    """该模型的执行路径是否写决策审计。拿不准(判别符导入失败)时报 None, 不猜。"""
    try:
        from app.services.quant_models import (
            is_external_rebalance_model,
            is_intraday_model,
        )
        if is_intraday_model(m):
            mod = "intraday_signal"
        elif is_external_rebalance_model(m):
            mod = "bar_nn_server"
        else:
            mod = "model_runner"
    except Exception as e:
        logger.debug("只读查询面: 执行路径判别失败 %s: %s", getattr(m, "id", "?"), e)
        return {"audit_wired": None, "exec_path": "", "audit_writer": ""}
    path, writer = _AUDIT_PATHS[mod]
    wired = _AUDIT_WIRING_EVIDENCE[mod]
    if wired is None:
        from app.services.nn_resolver import private_models_enabled, private_model_component, PrivateModelUnavailable
        if not private_models_enabled():
            wired = False
        else:
            try:
                writer = getattr(private_model_component(mod), "AUDIT_WRITER", "")
                wired = bool(writer)
            except PrivateModelUnavailable:
                wired = None
    return {"audit_wired": wired,
            "exec_path": path, "audit_writer": writer}


# 三态的释义放顶层一份(而不是每个模型复制一段中文) —— 列表模式 100 个模型时,
# 逐模型带长文本能把响应撑大一倍, 而这几句话对所有模型是同一句。
_AUDIT_LEGEND = {
    "has_decisions": "该路径写决策审计, 且窗口内有决策记录",
    "wired_no_decisions": ("该路径**会写**决策审计但一条都没有 ⇒ 是真的没有信号走到决策"
                           "这一步(有信息量; 常见原因是弱市 regime 总闸在更上游就 return "
                           "了, 对照顶层 market_regime 看)"),
    "not_wired": ("该路径**不写**决策审计 ⇒ total=0 不代表没有决策, 只代表这里看不到; "
                  "别拿它当'这个模型没动作'的证据"),
    "unknown": "判别不出该模型走哪条执行路径, 不猜",
}


def _decisions_with_audit_state(cell: dict, m, dec_meta: dict) -> dict:
    """给决策段补上三态。`total: 0` 从此有三种可读的含义, 不再是一个哑巴 0。"""
    d = dict(cell)
    w = _audit_wiring(m)
    d.update(w)
    if w["audit_wired"] is None:
        d["audit_status"] = "unknown"
    elif not w["audit_wired"]:
        d["audit_status"] = "not_wired"
    elif d.get("total"):
        d["audit_status"] = "has_decisions"
    else:
        d["audit_status"] = "wired_no_decisions"
        if dec_meta.get("tail_truncated"):
            # 这一条只在真发生时才带上: 尾部截断会让"零决策"变成不可信的结论
            d["audit_note"] = "⚠️决策日志按尾部截断读取, 更早的记录不在本次统计内"
    return d


def build(data_dir, models, *, repo=None, last_prices_fn=None, equity_points: int = 60,
          decisions: int = 20, detail: bool = False) -> dict:
    '组装只读运行数据'
    data_dir = str(data_dir)
    from app.services.live_metrics import compute
    warnings: list[str] = []

    # 1) 先扫一遍全部选中模型的持仓, 合并成一个 codes 集合 → **一次**取价
    states: dict[str, dict | None] = {}
    codes: set[str] = set()
    for m in models:
        st, ok = _account_state(data_dir, m.id)
        states[m.id] = st
        if not ok:
            warnings.append(f"{m.id}: 模拟盘账户文件损坏(未隔离, 保持原样待人工核查)")
        codes.update((st or {}).get("positions") or {})
    last_prices: dict[str, float] = {}
    if codes and last_prices_fn is not None:
        try:
            last_prices = last_prices_fn(sorted(codes)) or {}
        except Exception as e:
            warnings.append(f"最新价查询失败, 持仓改按成本价估值: {str(e)[:80]}")

    # 2) 运行标记 / 跟随关系: 直接读文件(损坏如实报, 不隔离)
    markers, markers_ok = _read_json(Path(data_dir) / "model_runs.json")
    if not markers_ok:
        warnings.append("model_runs.json 损坏(未隔离): 运作日期不可信")
    follows, follows_ok = _read_json(Path(data_dir) / "follows.json")
    if not follows_ok:
        warnings.append("follows.json 损坏(未隔离): 跟随数据不可信")
    markers = markers if isinstance(markers, dict) else {}
    follows = follows if isinstance(follows, dict) else {}
    today = datetime.now(_CN_TZ).date().isoformat()

    # 3) 决策日志一趟扫完(不逐模型重复读整个文件)
    dec_by_model, dec_meta = _scan_decisions(
        data_dir, {m.id for m in models}, decisions, detail)


    lm_by_id: dict[str, dict] = {}
    for m in models:
        try:
            lm_by_id[m.id] = compute(data_dir, m, last_prices=last_prices)
        except Exception as e:      # 单模型算不出来不该让整份报告 500
            lm_by_id[m.id] = {"error": str(e)[:120]}
            warnings.append(f"{m.id}: 实盘指标计算失败 {str(e)[:80]}")
    firsts = [str(v.get("first_trade") or "") for v in lm_by_id.values()]
    firsts = [f for f in firsts if f]
    if firsts:
        series, series_err = _market_series(repo, min(firsts))
    else:
        # 一个模型都没成交过 —— 不必扫行情库(基准本来就无从谈起)
        series, series_err = [], "所选模型均无成交, 未查询行情"
    if series_err and firsts:
        warnings.append(f"市场基准不可用: {series_err}")
    # 前缀积算一次, 各模型的窗口切片就是 O(log n) —— 窗口高度重叠, 逐模型线性扫是浪费
    mkt_idx = _market_index(series)
    # 总闸状态**取一次**: 顶层 market_regime 与逐模型的暴露披露共用同一份
    # (market_state 自带 10 分钟共享缓存, 但"同一份返回体里两个数来自两次取用"本身
    # 就是口径分叉的入口 —— 同"最新价批量取一次"的纪律)
    regime = _market_regime(repo, data_dir)

    out_models = []
    for m in models:
        st = states.get(m.id)
        lm = lm_by_id[m.id]
        mk = markers.get(m.id)
        dates = [str(x) for x in mk] if isinstance(mk, list) else (
            [str(mk)] if isinstance(mk, str) and mk else [])
        followers = {u: info for u, info in follows.items()
                     if isinstance(info, dict) and info.get("model_id") == m.id}
        params = (m.genome.params or {}) if getattr(m, "genome", None) else {}
        eq_rows = _equity_rows(data_dir, m.id)      # 权益摘要与平均暴露共用这一次读
        out_models.append({
            # 身份
            "id": m.id, "name": m.name, "source": m.source, "status": m.status,
            "listed": m.listed, "strategy_id": m.genome.strategy_id,
            "model_kind": str(params.get("model_kind") or ""),
            "initial_capital": m.initial_capital,
            "created_at": m.created_at, "updated_at": m.updated_at,
            "listed_at": m.listed_at,

            "training": _training(m),
            "live_metrics": lm,


            "benchmark": _benchmark(mkt_idx, series_err, lm, st, eq_rows),
            "cash": round(float((st or {}).get("cash") or 0), 2),
            "positions": _positions(st, last_prices),
            # 真实/名义暴露双报: 顶层 market_regime.nn_gate 报的是**闸值**(只挡新开仓),
            # 与"这个模型此刻真实持着多少钱"是两个数, 弱市能差 3.6 倍。两个都给。
            "exposure_disclosure": _exposure_disclosure(m, st, last_prices, regime),
            "equity": _equity(eq_rows, equity_points, detail),
            # 运行侧
            "run": {
                # 取 max 而非末元素: 写入方是排好序的, 但"最近一次"不该依赖这个假设
                "last_run_date": max(dates) if dates else "",
                "ran_today": today in dates,
                "run_days_kept": len(dates),
                # 标记文件损坏时"没运作过"是假的, 必须能分辨
                "source_ok": markers_ok,
            },
            "decisions": _decisions_with_audit_state(
                dec_by_model.get(m.id) or _empty_decisions(detail), m, dec_meta),
            # 跟随侧: 投递游标决定重复投递/漏投, 是排查跟随断链的第一现场
            "follow": {
                "followers": len(followers),
                "cursors": {u: int(info.get("consumed_ledger_idx") or 0)
                            for u, info in followers.items()},
                "source_ok": follows_ok,
            },
        })

    return {
        "as_of": datetime.now(_CN_TZ).isoformat(timespec="seconds"),
        "count": len(out_models),
        "detail": detail,
        # 明确告诉调用方给了什么没给什么 —— 列表模式砍掉明细是**声明过的**取舍
        "included": ("身份/训练/实盘指标/持仓/权益摘要/运行标记/决策计数与skip原因/跟随"
                     + ("/最近权益曲线/最近决策原文" if detail else "")),
        "omitted": "" if detail else (
            f"逐点权益曲线与决策原文(全量约100模型×{equity_points}点×{decisions}条≈2MB)。"
            f"传 model_id 查单个模型即返回。"),
        "priced_codes": len(last_prices),
        "position_codes": len(codes),
        # 两道市场总闸的当前状态 —— "为什么这批模型集体不交易"的直接答案。
        # ⚠️ 其中 nn_gate.exposure 是**新开仓闸值**, 不是持仓比例: 它只挡新开仓、
        # 不减已有持仓。每个模型真实持着多少看 models[].exposure_disclosure。
        "market_regime": regime,
        "exposure_caliber": (
            "新开仓名额限制不减已有持仓。请分别查看 exposure_disclosure 中的 nominal、"
            "actual 与 actual_over_nominal，缺少行情时以来源和错误说明为准。"),
        "benchmark_caliber": (
            "全市场逐日等权(每日收盘再平衡)再复利 —— **不是**区间首尾比, 两者在窗口内"
            "有进出的样本上不等价: 逐日口径下新股/停牌复牌只在它有截面收益的那些天参与, "
            "首尾比则要求全程有价、会整只丢掉。窗口 = (首笔成交日, 行情最后一日], "
            "**不含首笔成交当天**(资金那天才进场)。"
            "除权处理: kline_daily 未前复权, 按板块单日涨跌幅上限(主板11%/双创21%/北交31%, "
            "与四榜 market_overview_builder._pct_cap 同一套)把除权跳变剔出当日截面。"
            "残余偏差: ①上限之内的除权跳变(如双创 15% 除权)漏网, 方向偏负(把大盘做低="
            "高估模型超额), 量级看 market_return 与 market_return_untrimmed 的差; "
            "②剔除是**整只票当天不参与**而非置零, 当日等权是在存活样本上取的; "
            "③根治办法是接 adj_factor 前复权, 不在本次范围内。"
            "market_return_median(截面中位数复利)是第二把量尺: 它天然免疫除权但不是等权, "
            "截面右偏使它系统性低于等权。"
            "⚠️**解读规则(最重要的一条)**: **低暴露策略应看绝对收益(model_return)"
            "而不是 excess**。excess 隐含'模型全程满仓'的假设, 而 T+1 出场的盘中策略"
            "大部分时间空仓 —— 在下跌的市场里空着不动本身就'跑赢', 那不是选股能力。"
            "每个模型同时返回 "
            "benchmark.exposure(窗口内平均暴露)与 excess 的拆解 "
            "(excess = cash_effect + exposure_adjusted_excess), 并用 excess_status "
            "三态标明这个 excess 能不能拿来下结论; 暴露算不出来时拆解项一律 null。"),
        "decision_audit_legend": _AUDIT_LEGEND,
        "excess_status_legend": _EXCESS_STATUS_LEGEND,
        "decision_scan": dec_meta,
        "artifacts": _artifacts(data_dir, models),
        "warnings": warnings,
        "models": out_models,
    }
