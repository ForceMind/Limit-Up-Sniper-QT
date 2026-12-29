'dev_stub.py 的数据加载与形状转换函数(纯函数, 不含 HTTP/路由)'

import json
import os
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone


# 无 export 的模型只能拼最小 genome, 这是回退来源标记(附加到 note 末尾)
STUB_GENOME_MARK = "(桩: 参数缺省)"
# 已清仓周期的持有天数: 真后端算交易日, 桩只有成交流水算不出交易日历
HOLDING_DAYS_CALIBER = "桩: 自然日(真后端为交易日)"

RECENT_TRADES_LIMIT = 20

# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------

def _read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


class Store:
    """启动时一次性把快照读进内存; 运行期只读, 不落盘。"""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.runtime = _read_json(os.path.join(data_dir, "model_runtime.json"))
        # 保持 model_runtime.json 里的原始顺序(/api/models 按此顺序返回)
        self.by_id = OrderedDict()
        for m in self.runtime.get("models") or []:
            mid = m.get("id")
            if mid:
                self.by_id[mid] = m
        # 只有部分模型带 export / rt / trades 三件套
        self.exports = {}
        self.rts = {}
        self.trades = {}
        for mid in self.by_id:
            p = os.path.join(data_dir, "export_%s.json" % mid)
            if os.path.exists(p):
                self.exports[mid] = (_read_json(p) or {}).get("model") or {}
            p = os.path.join(data_dir, "rt_%s.json" % mid)
            if os.path.exists(p):
                self.rts[mid] = _read_json(p) or {}
            p = os.path.join(data_dir, "trades_%s.json" % mid)
            if os.path.exists(p):
                self.trades[mid] = (_read_json(p) or {}).get("trades") or []
        # 操作审计账(/lifecycle 用): 文件缺失→None, 与真后端"目录不存在"同一档待遇
        p = os.path.join(data_dir, "ops_audit.json")
        self.ops_audit = _read_json(p) if os.path.exists(p) else None

    @property
    def market_regime(self):
        return self.runtime.get("market_regime") or {}

    def rt_recent_decisions(self, mid):
        rt = self.rts.get(mid)
        if not rt:
            return []
        models = rt.get("models") or []
        if not models:
            return []
        return (models[0].get("decisions") or {}).get("recent") or []


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _f(value, default=0.0):
    """把可能缺失/为 None 的数值取成 float(仅用于求和这类算术, 不用于展示字段)。"""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _pct(part, base):
    """百分数(真后端 snapshot 给的就是百分数, 前端直接 .toFixed(2) 加 %)。"""
    base = _f(base)
    if not base:
        return 0.0
    return round(_f(part) / base * 100, 2)


def engine_of(rm):
    """引擎判定: 与真后端一致的一套判据, genome.params.engine 与 accounts.engine 共用。"""
    if rm.get("strategy_id") == "intraday_news":
        return "intraday_engine"
    if str(rm.get("model_kind") or "").startswith("bar_nn"):
        return "external_rebalance"
    return ""


def market_value_of(rm):
    positions = rm.get("positions") or []
    return round(sum(_f(p.get("qty")) * _f(p.get("last_price")) for p in positions), 2)


def total_asset_of(rm):
    """总资产优先取快照的 live_metrics.total_asset; 缺失才由 现金+市值 兜底。"""
    lm = rm.get("live_metrics") or {}
    if lm.get("total_asset") is not None:
        return lm["total_asset"]
    return round(_f(rm.get("cash")) + market_value_of(rm), 2)


def total_pnl_of(rm):
    lm = rm.get("live_metrics") or {}
    if lm.get("total_pnl") is not None:
        return lm["total_pnl"]
    return round(_f(total_asset_of(rm)) - _f(rm.get("initial_capital")), 2)


# ---------------------------------------------------------------------------
# 形状转换: 模型
# ---------------------------------------------------------------------------

def model_entry(store, mid):
    """/api/models 的单条形状(前端 QuantModel), 含 live_metrics 与 cost_caliber。"""
    rm = store.by_id[mid]
    exp = store.exports.get(mid)
    training = rm.get("training") or {}

    if exp:
        genome = exp.get("genome")
        metrics = exp.get("metrics")
        window = exp.get("window") or {}
        note = exp.get("note") or ""
        trial_started_at = exp.get("trial_started_at") or ""
    else:
        # 没有 export 快照 → 只能拼最小 genome / 从 training 拼 metrics,
        # 这是回退, 因此 note 末尾必须带来源标记。
        genome = {
            "strategy_id": rm.get("strategy_id"),
            "params": {"engine": engine_of(rm), "model_kind": rm.get("model_kind")},
            "holding_days": 1,
            "max_positions": 5,
            "max_exposure_pct": 1.0,
            "position_sizing": "equal",
            "stop_loss": None,
        }
        metrics = {
            "sharpe": training.get("sharpe"),
            "total_return": 0,
            "annual_return": 0,
            "max_drawdown": 0,
            "win_rate": 0,
            "n_trades": 0,
            "dsr": training.get("dsr"),
            "dsr_significant": training.get("dsr_significant"),
            # 三态位: 桩拼不出"是否真的算过", 只能给 null(前端 DsrBadge 靠它区分)
            "dsr_evaluated": None,
            "n_trials": training.get("n_trials"),
            "pbo": training.get("pbo"),
            "pbo_overfit": training.get("pbo_overfit"),
        }
        window = {"start": training.get("data_start"), "end": training.get("data_end")}
        note = ""
        trial_started_at = ""
        note = (note + " " + STUB_GENOME_MARK) if note else STUB_GENOME_MARK

    live = rm.get("live_metrics")
    if not live or not live.get("has_live"):
        live = None

    return {
        "id": rm.get("id"),
        "name": rm.get("name"),
        "source": rm.get("source"),
        "status": rm.get("status"),
        "listed": bool(rm.get("listed")),
        "listed_at": rm.get("listed_at"),
        "trial_started_at": trial_started_at,
        "created_at": rm.get("created_at"),
        "updated_at": rm.get("updated_at"),
        "initial_capital": rm.get("initial_capital"),
        "bound_to_paper": False,
        "note": note,
        "window": window,
        "genome": genome,
        "metrics": metrics,
        "live_metrics": live,
        # 成本口径快照里没有 → 不猜
        "cost_caliber": None,
    }


def model_to_json(store, mid):
    '/api/models/{id} 的形状 = to_json(): 没有 live_metrics / cost_caliber,'
    out = model_entry(store, mid)
    out.pop("live_metrics", None)
    out.pop("cost_caliber", None)
    exp = store.exports.get(mid) or {}
    out["lineage"] = exp.get("lineage") if exp else {}
    out["backtest_curve"] = exp.get("backtest_curve") if exp else []
    out["artifact_digests"] = exp.get("artifact_digests") if exp else {}
    if out["lineage"] is None:
        out["lineage"] = {}
    if out["backtest_curve"] is None:
        out["backtest_curve"] = []
    if out["artifact_digests"] is None:
        out["artifact_digests"] = {}
    return out


# ---------------------------------------------------------------------------
# 形状转换: 账户 / 成交 / 曲线
# ---------------------------------------------------------------------------

def position_rows(rm):
    rows = []
    for p in rm.get("positions") or []:
        qty = _f(p.get("qty"))
        cost_amount = _f(p.get("cost_amount"))
        last_price = _f(p.get("last_price"))
        mv = round(qty * last_price, 2)
        pnl = round(mv - cost_amount, 2)
        rows.append({
            "code": p.get("code"),
            # 快照里 name 常是空串 —— 原样给, 不拿 code 顶替
            "name": p.get("name"),
            "qty": p.get("qty"),
            "available_qty": p.get("available_qty"),
            "cost_price": round(cost_amount / qty, 3) if qty else 0,
            "last_price": p.get("last_price"),
            "market_value": mv,
            "pnl": pnl,
            "pnl_pct": round(pnl / cost_amount * 100, 2) if cost_amount else 0,
            "price_source": "realtime",
            "priced": True,
        })
    return rows


def trade_rows(store, mid, newest_first=True, limit=None):
    """成交流水: 快照是时间正序, 前端要最新在前。time 缺失给空串, 不拿 date 冒充。"""
    trades = store.trades.get(mid) or []
    seq = list(reversed(trades)) if newest_first else list(trades)
    if limit is not None:
        seq = seq[:limit]
    return [{
        "date": t.get("date"),
        "time": t.get("time") or "",
        "side": t.get("side"),
        "code": t.get("code"),
        "name": t.get("name"),
        "price": t.get("price"),
        "qty": t.get("qty"),
        "amount": t.get("amount"),
        "fee": t.get("fee"),
    } for t in seq]


def action_rows(store, mid, limit=None):
    """limit=None 表示不截断(/detail 的 actions 要全量)。"""
    trades = store.trades.get(mid) or []
    seq = list(reversed(trades))
    if limit is not None:
        seq = seq[:limit]
    return [{
        "date": t.get("date"),
        "time": t.get("time") or "",
        "side": t.get("side"),
        "code": t.get("code"),
        "name": t.get("name"),
        "price": t.get("price"),
        "qty": t.get("qty"),
        "reason": t.get("reason") or "",
    } for t in seq]


def account_snapshot(store, mid):
    """PaperSnapshot + initial_capital/listed。"""
    rm = store.by_id[mid]
    initial_capital = rm.get("initial_capital")
    total_asset = total_asset_of(rm)
    total_pnl = total_pnl_of(rm)
    return {
        "cash": rm.get("cash"),
        "market_value": market_value_of(rm),
        "total_asset": total_asset,
        "total_pnl": total_pnl,
        "total_pnl_pct": _pct(total_pnl, initial_capital),
        "positions": position_rows(rm),
        "recent_trades": trade_rows(store, mid, newest_first=True, limit=RECENT_TRADES_LIMIT),
        "initial_capital": initial_capital,
        "listed": bool(rm.get("listed")),
    }


def run_curve(store, mid):
    """运行收益曲线(真后端口径): 按已实现盈亏逐日累加, 起点 = 初始资金。
    只有 SELL 计入 realized_pnl(缺该字段按 0), 但任何有成交的交易日都要建桶。"""
    trades = store.trades.get(mid)
    if not trades:
        return []
    buckets = OrderedDict()
    for t in trades:
        day = str(t.get("date") or "")[:10]
        if not day:
            continue
        if day not in buckets:
            buckets[day] = 0.0
        if t.get("side") == "SELL":
            buckets[day] += _f(t.get("realized_pnl"))
    cum = _f(store.by_id[mid].get("initial_capital"))
    out = []
    for day in sorted(buckets):
        cum += buckets[day]
        out.append({"date": day, "equity": round(cum, 2)})
    return out


def closed_positions(store, mid):
    """按代码做 FIFO 周期回放: 第一笔 BUY 开周期, 持仓数量回到 0(或 <=0)关周期。
    没有开着的周期时出现的 SELL不归入任何周期, 不为它凭空造买入。"""
    trades = store.trades.get(mid)
    if not trades:
        return []
    open_cycles = {}   # code -> {"qty": 累计持仓, "trades": [...]}
    closed = []

    def close(code, cycle):
        rows = cycle["trades"]
        buy_amount = round(sum(_f(t.get("amount")) for t in rows if t.get("side") == "BUY"), 2)
        sell_amount = round(sum(_f(t.get("amount")) for t in rows if t.get("side") == "SELL"), 2)
        fee = round(sum(_f(t.get("fee")) for t in rows), 2)
        entry_date = rows[0].get("date")
        exit_date = rows[-1].get("date")
        name = ""
        for t in rows:
            if t.get("name"):
                name = t["name"]
                break
        closed.append({
            "code": code,
            "name": name,
            "entry_date": entry_date,
            "exit_date": exit_date,
            "holding_days": _natural_days(entry_date, exit_date),
            # 真后端算交易日, 桩只有流水算不出交易日历 → 必须带来源标记
            "holding_days_caliber": HOLDING_DAYS_CALIBER,
            "total_buy_amount": buy_amount,
            "total_sell_amount": sell_amount,
            "total_fee": fee,
            "net_pnl": round(sell_amount - buy_amount - fee, 2),
            "trades": [{
                "date": t.get("date"),
                "time": t.get("time") or "",
                "side": t.get("side"),
                "price": t.get("price"),
                "qty": t.get("qty"),
                "amount": t.get("amount"),
            } for t in rows],
        })

    for t in trades:
        code = t.get("code")
        side = t.get("side")
        cycle = open_cycles.get(code)
        if cycle is None:
            if side != "BUY":
                continue          # 无持仓的 SELL: 跳过, 不开周期
            cycle = {"qty": 0.0, "trades": []}
            open_cycles[code] = cycle
        cycle["trades"].append(t)
        cycle["qty"] += _f(t.get("qty")) * (1 if side == "BUY" else -1)
        if cycle["qty"] <= 0:
            close(code, cycle)
            del open_cycles[code]

    closed.sort(key=lambda c: str(c.get("exit_date") or ""), reverse=True)
    return closed


def _natural_days(entry_date, exit_date):
    try:
        a = datetime.strptime(str(entry_date)[:10], "%Y-%m-%d")
        b = datetime.strptime(str(exit_date)[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    return (b - a).days


def account_summary(store, mid):
    """/detail 里的 account 块: 与 /account 的同名字段一致。"""
    snap = account_snapshot(store, mid)
    return {k: snap[k] for k in ("total_asset", "cash", "positions", "total_pnl", "total_pnl_pct")}


def accounts_list(store):
    """/api/models/accounts: 只含上架模型, 按 total_pnl_pct 降序(真后端排法)。"""
    items = []
    for mid, rm in store.by_id.items():
        if not rm.get("listed"):
            continue
        lm = rm.get("live_metrics") or {}
        initial_capital = rm.get("initial_capital")
        total_asset = total_asset_of(rm)
        total_pnl = total_pnl_of(rm)

        # 今日盈亏基线 = 上一交易日收盘净值; 没有基线就明说没有, 不拿 0 冒充
        equity = rm.get("equity") or {}
        last_total = equity.get("last_total") if equity else None
        if last_total is None:
            today_pnl = None
            today_pnl_pct = None
            today_pnl_status = "no_baseline"
            today_pnl_base_date = None
        else:
            today_pnl = round(_f(total_asset) - _f(last_total), 2)
            today_pnl_pct = _pct(today_pnl, last_total)
            today_pnl_status = "ok"
            today_pnl_base_date = equity.get("last_date")

        n_trades_total = lm.get("n_orders")
        if n_trades_total is None:
            n_trades_total = lm.get("n_trades")
        if n_trades_total is None:
            n_trades_total = 0

        items.append({
            "id": mid,
            "name": rm.get("name"),
            "source": rm.get("source"),
            "initial_capital": initial_capital,
            "engine": engine_of(rm),
            "total_asset": total_asset,
            "cash": rm.get("cash"),
            "market_value": market_value_of(rm),
            "total_pnl": total_pnl,
            "total_pnl_pct": _pct(total_pnl, initial_capital),
            "n_positions": len(rm.get("positions") or []),
            "today_trades": lm.get("today_trades") if lm.get("today_trades") is not None else 0,
            "n_trades_total": n_trades_total,
            "today_pnl": today_pnl,
            "today_pnl_pct": today_pnl_pct,
            "today_pnl_status": today_pnl_status,
            "today_pnl_base_date": today_pnl_base_date,
        })
    items.sort(key=lambda it: _f(it.get("total_pnl_pct")), reverse=True)
    return {"items": items, "count": len(items)}


# ---------------------------------------------------------------------------
# 形状转换: 单模型运行详情(阶段2 /api/models/{id}/runtime)
# ---------------------------------------------------------------------------

#: 桩没有落同期市场逐日行情序列, 现算不出基准线 —— 恒为 null + 中文原因, 不给空数组/编造点位。
_MARKET_CURVE_STATUS_STUB = {
    "available": False, "points": 0,
    "source": "stub: 未提供同期市场逐日行情序列",
    "reason": ("开发桩提供合成摘要，没有提供原始"
               "逐日行情序列, 现算不出基准线; 真实后端由行情库现查现算。"),
}


def _tail(seq, n):
    """seq 最后 n 项; n<=0 给空表(Python 切片 seq[-0:] 等于全表, 必须特判)。"""
    return seq[-n:] if n > 0 else []


def runtime_view(store, mid, equity_points, decisions):
    '/api/models/{id}/runtime: 单模型条目平铺到顶层 + 顶层上下文 + market_curve'
    rt = store.rts.get(mid)
    res = rt if rt else store.runtime
    entry = (rt.get("models") or [{}])[0] if rt else store.by_id[mid]
    out = {k: v for k, v in res.items() if k not in ("models", "count")}
    out.update(entry)
    out["detail"] = True   # /runtime 恒为明细模式, 不随快照捕获时的模式走

    eq = out.get("equity")
    if isinstance(eq, dict) and "curve" in eq:
        out["equity"] = dict(eq, curve=_tail(eq.get("curve") or [], equity_points))

    dec = out.get("decisions")
    if isinstance(dec, dict) and "recent" in dec:
        out["decisions"] = dict(dec, recent=(dec.get("recent") or [])[:decisions])

    out["market_curve"] = None
    st = dict(_MARKET_CURVE_STATUS_STUB)
    out["market_curve_status"] = st
    # 重建新列表再赋值(不能 .append): warnings 可能是多个模型共享的同一个列表对象
    out["warnings"] = list(out.get("warnings") or []) + [
        "同期市场逐日曲线不可用: " + st["reason"]]
    return out


_SUMMARY_OMITTED = (
    "决策明细与决策计数(decisions 段)、持仓明细、暴露披露、产物指纹 —— 列表页用不到, "
    "要看去 /api/models/{id}/runtime。equity.curve 只给最近 equity_points 点。")


def _slim_benchmark(b):
    """摘要页的基准段裁剪: 砍掉长文本(caveat 等), 保留能下结论必需的数字与状态。"""
    ex = b.get("exposure") or {}
    return {
        "available": bool(b.get("available")), "reason": b.get("reason") or "",
        "start": b.get("start") or "", "end": b.get("end") or "",
        "trading_days": b.get("trading_days"), "model_return": b.get("model_return"),
        "market_return": b.get("market_return"), "excess": b.get("excess"),
        "excess_status": b.get("excess_status") or "unavailable",
        "market_return_at_exposure": b.get("market_return_at_exposure"),
        "exposure_adjusted_excess": b.get("exposure_adjusted_excess"),
        "cash_effect": b.get("cash_effect"),
        "exposure": {"method": ex.get("method") or "unavailable",
                     "avg_exposure": ex.get("avg_exposure"),
                     "approximate": bool(ex.get("approximate")),
                     "days_in_market_pct": ex.get("days_in_market_pct"),
                     "reason": ex.get("reason") or ""},
    }


def _summary_item(e, equity_points):
    eq = e.get("equity") or {}
    run = e.get("run") or {}
    follow = e.get("follow") or {}
    return {
        "id": e.get("id"), "name": e.get("name"), "source": e.get("source"),
        "status": e.get("status"), "listed": e.get("listed"),
        "listed_at": e.get("listed_at"), "created_at": e.get("created_at"),
        "strategy_id": e.get("strategy_id"), "model_kind": e.get("model_kind"),
        "initial_capital": e.get("initial_capital"),
        # live_metrics 原样透传, 不二次加工(has_live=False 时前端自己认 "—")
        "live_metrics": e.get("live_metrics"),
        "benchmark": _slim_benchmark(e.get("benchmark") or {}),
        "equity": {"points": eq.get("points", 0), "first_date": eq.get("first_date", ""),
                   "first_total": eq.get("first_total"), "last_date": eq.get("last_date", ""),
                   "last_total": eq.get("last_total"),
                   "cost_fallback_days": eq.get("cost_fallback_days", 0),
                   "curve": _tail(eq.get("curve") or [], equity_points)},
        "follow": {"followers": follow.get("followers", 0),
                   "source_ok": follow.get("source_ok", True)},
        "run": {"last_run_date": run.get("last_run_date", ""), "ran_today": run.get("ran_today", False),
                "source_ok": run.get("source_ok", True)},
    }


def runtime_summary_body(store, listed_only, equity_points):
    """/runtime_summary 的响应体, 不含 cached/cache_age_seconds(那层缓存包装在 dev_stub.py)。"""
    entries = []
    for mid in store.by_id:
        rt = store.rts.get(mid)
        e = (rt.get("models") or [{}])[0] if rt else store.by_id[mid]
        if listed_only and not e.get("listed"):
            continue
        entries.append(e)
    res = store.runtime
    return {
        "as_of": res.get("as_of"), "count": len(entries),
        "listed_only": bool(listed_only), "equity_points": int(equity_points),
        "items": [_summary_item(e, equity_points) for e in entries],
        "market_regime": res.get("market_regime"),
        "excess_status_legend": res.get("excess_status_legend"),
        "benchmark_caliber": res.get("benchmark_caliber"),
        "omitted": _SUMMARY_OMITTED, "warnings": list(res.get("warnings") or []),
    }


# ---------------------------------------------------------------------------
# 形状转换: 成交流水分页(阶段2 /api/models/{id}/trades)
# ---------------------------------------------------------------------------

_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")

#: 冲正记录幂等键前缀, 判据同真后端 services/trade_reversal(side=BUY 且
#: source_action_id 形如 restore_<原SELL的id>)。桩里 /actions 当前没做这层过滤,
#: 这里照真后端的纯结构判断原样搬一份, 不是另写一套口径。
_RESTORE_PREFIX = "restore_"

_LEDGER_STATUS_CN = {
    "ok": "",
    "no_account": "该模型还没有模拟盘账户文件(尚未开始试运行/上架), 不是没有成交",
}


def _excluded_trade_ids(trades):
    """扫描 trades, 返回冲正配对里应在展示中排除的 source_action_id 集合。"""
    excluded = set()
    for t in trades:
        sid = str(t.get("source_action_id") or "")
        if sid.startswith(_RESTORE_PREFIX) and str(t.get("side") or "").upper() == "BUY":
            excluded.add(sid)
            excluded.add(sid[len(_RESTORE_PREFIX):])
    return excluded


def _trade_item(t):
    side = str(t.get("side") or "").upper()
    fd = t.get("fee_detail")
    sid = str(t.get("source_action_id") or "")
    return {
        "date": str(t.get("date") or ""), "time": str(t["time"]) if t.get("time") else None,
        "side": side, "code": str(t.get("code") or ""), "name": str(t.get("name") or ""),
        "price": t.get("price"), "qty": t.get("qty"), "amount": t.get("amount"),
        "fee": t.get("fee"),
        # 缺 fee_detail 给 null 不补 0(补 0 会被读成"没费用"); realized_pnl 只有卖出记录才有
        "fee_detail": fd if isinstance(fd, dict) else None,
        "realized_pnl": t.get("realized_pnl") if side == "SELL" else None,
        "source_action_id": sid or None,
    }


def trades_page(store, mid, limit, offset, side, month):
    """/api/models/{id}/trades 的形状: 分页 + 费用拆分 + 已实现盈亏 + 冲正排除。"""
    raw = store.trades.get(mid)
    status = "ok" if mid in store.trades else "no_account"
    raw = raw or []
    excluded = _excluded_trade_ids(raw)
    rows = [t for t in raw if str(t.get("source_action_id") or "") not in excluded]
    n_excluded = len(raw) - len(rows)

    side_u = str(side or "").strip().upper()
    if side_u in ("BUY", "SELL"):
        rows = [t for t in rows if str(t.get("side") or "").upper() == side_u]
    else:
        side_u = ""    # 桩不做 400 校验, 无法识别的 side 值当"不筛选"处理

    mon = str(month or "").strip()
    if _MONTH_RE.match(mon):
        rows = [t for t in rows if str(t.get("date") or "")[:7] == mon]
    else:
        mon = ""

    total = len(rows)
    page = list(reversed(rows))[offset: offset + limit]     # 最新在前
    return {
        "model_id": mid, "items": [_trade_item(t) for t in page],
        "total": total, "limit": limit, "offset": offset,
        "side": side_u, "month": mon, "order": "date_desc",
        "excluded_reversed": n_excluded, "ledger_status": status,
        "ledger_note": _LEDGER_STATUS_CN[status],
    }


# ---------------------------------------------------------------------------
# 形状转换: 生命周期时间线(阶段2 /api/models/{id}/lifecycle)
# ---------------------------------------------------------------------------

# 示例审计记录的覆盖起点。
_AUDIT_LEDGER_STARTED = "2025-06-04"
_AUDIT_COVERAGE_NOTE = (
    f"开发桩从 {_AUDIT_LEDGER_STARTED} 提供操作审计示例。早于 audit_since 的上架/下架/状态变更"
    "没有留痕, 时间线上的空白只代表当时没有账本, 不代表没有发生过。")

_STATUS_CN = {"candidate": "候选", "running": "试运行", "active": "启用", "archived": "归档"}
_FIELD_CN = {"listed": "上架", "status": "状态", "initial_capital": "资金档",
             "artifact_digests": "权重产物指纹", "name": "名称"}
_ACTION_CN = {
    "model_created": "创建模型", "model_state_change": "状态变更",
    "task:set_listed": "远程任务: 上架/下架", "task:model_delete": "远程任务: 删除模型",
    "task:restart_trial": "远程任务: 重新开始试运行",
}
#: HTTP 中间件记的是 http:POST /api/models/<id>/xxx —— 按后缀翻译成中文。
_HTTP_SUFFIX_CN = {
    "list": "后台操作: 上架/下架", "status": "后台操作: 设置模型状态",
    "bind": "后台操作: 绑定/解绑模拟盘", "backtest": "后台操作: 回测评估",
    "reflect": "后台操作: 交割复盘",
}


def _fmt_value(field, v):
    if field == "status":
        return _STATUS_CN.get(str(v), str(v))
    if field == "listed":
        return "已上架" if v else "未上架"
    if field == "artifact_digests":
        return "(指纹变更)"
    return str(v)


def _describe(rec):
    """一条审计记录的中文描述。⚠️ 绝不把 actor(真实身份)拼进描述, 只放自己字段。"""
    action = str(rec.get("action") or "")
    detail = rec.get("detail") if isinstance(rec.get("detail"), dict) else {}
    if action == "model_created":
        return (f"创建模型「{detail.get('name') or ''}」"
                f"(状态 {_STATUS_CN.get(str(detail.get('status')), detail.get('status'))}, "
                f"{'已上架' if detail.get('listed') else '未上架'})")
    if action == "model_state_change":
        chg = detail.get("changes") if isinstance(detail.get("changes"), dict) else {}
        parts = [f"{_FIELD_CN.get(k, k)} {_fmt_value(k, v[0])}→{_fmt_value(k, v[1])}"
                 for k, v in chg.items() if isinstance(v, list) and len(v) == 2]
        return "状态变更: " + ("; ".join(parts) if parts else "(无可读的字段变化)")
    if action in _ACTION_CN:
        return _ACTION_CN[action]
    if action.startswith("http:"):
        suffix = action.rstrip("/").rsplit("/", 1)[-1]
        cn = _HTTP_SUFFIX_CN.get(suffix)
        if cn:
            return cn + ("" if rec.get("ok", True) else "(失败)")
        return f"后台写操作: {action[5:]}"
    if action.startswith("task:"):
        return f"远程任务: {action[5:]}"
    return f"操作: {action}"


def _as_dt(s):
    """ISO 字符串→带时区 datetime, 解析不了给 None。⚠️ 必须解析后再比大小: 模型
    时间戳是 UTC、审计账是北京时间, 直接比字符串会把同一瞬间判成"模型更早"。"""
    try:
        d = datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone(timedelta(hours=8)))     # 无时区按北京时间
    return d


def _mentions(obj, mid, depth=0):
    """detail 里是否提到这个 model_id(模型 id 定长, 子串匹配是安全的)。"""
    if depth > 4:
        return False
    if isinstance(obj, str):
        return mid in obj
    if isinstance(obj, dict):
        return any(_mentions(v, mid, depth + 1) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_mentions(v, mid, depth + 1) for v in obj)
    return False


def lifecycle_view(store, mid, limit):
    """/api/models/{id}/lifecycle 的形状: 模型自身时间戳 + ops_audit 里与该模型
    相关的事件(升序), 外加审计账覆盖起点的如实标注。"""
    m = model_entry(store, mid)
    out = {
        "model_id": mid, "name": m.get("name"),
        "model_timestamps": {k: m.get(k) for k in
                              ("created_at", "trial_started_at", "listed_at", "updated_at")},
        "audit_ledger_started": _AUDIT_LEDGER_STARTED,
        "audit_coverage_note": _AUDIT_COVERAGE_NOTE,
        "audit_since": None, "audit_since_status": "no_audit_ledger",
        "audit_months": [], "model_predates_audit": None,
        "events": [], "total": 0, "truncated": False, "warnings": [],
    }
    data = store.ops_audit
    if data is None:
        out["warnings"].append("尚无操作审计账本目录, 该模型的操作历史无从查起")
        return out

    rows = data.get("items") or []
    out["audit_months"] = data.get("months") or []
    stamps = [str(r.get("ts") or "") for r in rows if r.get("ts")]
    if stamps:
        out["audit_since"] = min(stamps)
        out["audit_since_status"] = "first_record"
        created, since = _as_dt(m.get("created_at")), _as_dt(out["audit_since"])
        if created and since:
            out["model_predates_audit"] = created < since
    else:
        out["warnings"].append("审计账本目录存在但一条记录都没有")

    hits = [r for r in rows
            if _mentions(str(r.get("action") or ""), mid) or _mentions(r.get("detail"), mid)]
    hits.sort(key=lambda r: str(r.get("ts") or ""))
    out["total"] = len(hits)
    out["truncated"] = len(hits) > limit
    out["events"] = [{
        # actor(管理后台内部用)原样返回, 但 _describe 绝不把它拼进 description
        "ts": str(r.get("ts") or ""), "actor": str(r.get("actor") or ""),
        "action": str(r.get("action") or ""), "description": _describe(r),
        "ok": bool(r.get("ok", True)), "detail": r.get("detail"),
    } for r in hits[:limit]]
    if out["model_predates_audit"]:
        out["warnings"].append(
            f"该模型创建于 {m.get('created_at')}, 早于审计账起点 {out['audit_since']} —— "
            "此前的上架/下架/状态变更没有留痕, 时间线在那之前是空白而非「没发生」")
    return out
