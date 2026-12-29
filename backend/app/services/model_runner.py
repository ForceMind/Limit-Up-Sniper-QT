'模拟交易的模型运行与跟随服务'
from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.services import universe
from app.services.model_runtime import (
    ModelRuntime,
    RouteOutcome,
    RunContext,
    RuntimeLedger,
)
from app.services.paper_account import PaperAccount, account_exists, max_affordable_qty
from app.services.quant_models import (
    ModelStore,
    ModelVersionConflict,
    QuantModel,
    is_external_rebalance_model,
)
from app.services.trade_calendar import close_hms

logger = logging.getLogger(__name__)

_FOLLOW_LOCK = threading.Lock()


_MARKER_LOCK = threading.Lock()


_ACTION_LOCKS: dict[str, threading.Lock] = {}
_ACTION_REGISTRY_LOCK = threading.Lock()


def _actions_lock(model_id: str) -> threading.Lock:
    """按 model_id 取 outbox 追加锁(与 `model_run_lock` 同一写法, 各自的注册表锁)。"""
    with _ACTION_REGISTRY_LOCK:
        lk = _ACTION_LOCKS.get(model_id)
        if lk is None:
            lk = threading.Lock()
            _ACTION_LOCKS[model_id] = lk
        return lk


def _run_marker_path(data_dir) -> Path:
    return Path(data_dir) / "model_runs.json"


_MARKER_KEEP_DAYS = 30   # 每模型保留最近 N 个已运作交易日


def _load_run_markers(data_dir) -> dict | None:
    'None=文件损坏(≠空)'
    try:
        from app.services.control_store import read_run_markers
        db = read_run_markers(data_dir)
        if db is not None:
            return db
    except Exception:
        pass
    p = _run_marker_path(data_dir)
    if p.with_suffix(".json.corrupt").exists():
        return None    # 损坏态持续, 直到人工核查后删除该备份文件
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.error("运行标记文件损坏(已备份.corrupt, fail-closed当日不运作, 需人工核查): %s (%s)",
                     p, str(e)[:80])
        try:
            p.replace(p.with_suffix(".json.corrupt"))
        except Exception:
            pass
        return None


def _marker_dates(markers: dict, model_id: str) -> list[str]:
    """取该模型已运作日期列表(兼容旧格式: 单字符串→单元素列表)。"""
    v = markers.get(model_id)
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        return [str(x) for x in v]
    return []


def already_ran(data_dir, model_id: str, trade_date: str) -> bool:
    '该模型是否已在指定交易日运作过(幂等键)'
    markers = _load_run_markers(data_dir)
    if markers is None:
        return True     # 损坏→fail-closed视为已运行(重复交易比漏一天更危险)
    if trade_date in _marker_dates(markers, model_id):
        return True
    try:
        from app.services.control_store import read_run_markers_shadow
        db_markers = read_run_markers_shadow(data_dir)
    except Exception:
        db_markers = None
    return db_markers is not None and trade_date in _marker_dates(db_markers, model_id)


def _mark_ran(data_dir, model_id: str, trade_date: str) -> None:
    from app.services.atomic_io import atomic_write_text
    # 不同模型经各自 run-lock 并发到达, 共享标记文件需独立锁串行化读改写
    with _MARKER_LOCK:
        markers = _load_run_markers(data_dir) or {}   # 损坏已备份→从空重建
        dates = _marker_dates(markers, model_id)
        if trade_date not in dates:
            dates.append(trade_date)
        markers[model_id] = sorted(dates)[-_MARKER_KEEP_DAYS:]   # 只留最近 N 日
        atomic_write_text(_run_marker_path(data_dir),
                          json.dumps(markers, ensure_ascii=False, indent=2))
    try:    # 影子写(主键(model_id, trade_date)=天然幂等键)
        from app.services.control_store import shadow_run_marker
        shadow_run_marker(data_dir, model_id, trade_date)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 跟踪关系(用户 → 上架模型)
# ---------------------------------------------------------------------------


_DOC_NS = "follows"
_DOC_KEY = "global"


def _doc_backend() -> str:
    from app.services.doc_store import backend
    return backend()


def _follows_path(data_dir) -> Path:
    return Path(data_dir) / "follows.json"


def _shadow_follows(data_dir, follows: dict) -> None:
    '跟随关系影子写(方案B第1步, fail-open)'
    try:
        from app.services.control_store import shadow_follows
        shadow_follows(data_dir, follows)
    except Exception:
        pass


def save_follows(data_dir, follows: dict, rev: int = 0) -> None:
    '写跟随关系的**唯一入口**: 落盘(文件或 doc_store) + 影子双写, 一起做'
    if _doc_backend() == "sqlite":
        from app.services import doc_store
        doc_store.sqlite_save(data_dir, _DOC_NS, _DOC_KEY, follows, rev)
        _shadow_follows(data_dir, follows)
        return
    from app.services.atomic_io import atomic_write_text
    atomic_write_text(_follows_path(data_dir),
                      json.dumps(follows, ensure_ascii=False, indent=2))
    _shadow_follows(data_dir, follows)


def _load_follows_file(data_dir) -> dict[str, dict]:
    '直接读 follows.json, 不经切读展示读——读-改-写的权威读源必须用这个'
    p = _follows_path(data_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.error("follows.json损坏(已备份.corrupt供恢复): %s (%s)", p, str(e)[:80])
        try:
            p.replace(p.with_suffix(".json.corrupt"))
        except Exception:
            pass
        return {}


def load_follows(data_dir) -> dict[str, dict]:

    if _doc_backend() == "sqlite":
        from app.services import doc_store
        payload, _rev = doc_store.sqlite_load(data_dir, _DOC_NS, _DOC_KEY)
        return payload or {}
    try:
        from app.services.control_store import read_follows
        db = read_follows(data_dir)
        if db is not None:
            return db
    except Exception:
        pass
    return _load_follows_file(data_dir)


def load_follows_for_update(data_dir) -> tuple[dict[str, dict], int]:
    '给 follow_model/unfollow/follow_engine.deliver 这类"读了要改、改完要写回"'
    if _doc_backend() == "sqlite":
        from app.services import doc_store
        payload, rev = doc_store.sqlite_load(data_dir, _DOC_NS, _DOC_KEY)
        return payload or {}, rev
    return _load_follows_file(data_dir), 0


def follow_model(data_dir, username: str, model: QuantModel,
                 last_prices: dict[str, float] | None = None) -> dict:
    '让用户的模拟账户跟随上架模型'
    from app.services.follow_engine import rebuild_outbox, seed_follow_account
    if not model.listed:
        return {"status": "error", "reason": "模型未上架, 不可跟踪"}
    account_id = f"user_{username}_{model.id}"
    with _FOLLOW_LOCK:
        follows, _rev = load_follows_for_update(data_dir)
        prev = follows.get(username)


        if prev and prev.get("model_id") == model.id and account_exists(data_dir, account_id):
            # 重复跟随同一模型且账户健在 → 不重置(账户在累积盈利, 重复点击不应清仓)。
            # 账户缺失(异常/手工删除)则继续往下重建。
            return {"status": "ok", "model_id": model.id, "account_id": account_id,
                    "message": "已在跟踪该模型"}
        # 1) 同一锁内: 先补全 outbox(崩溃恢复) → 取**账本游标** → seed —— 三者一致。
        # 游标语义=模型账本 trades 索引(账本事务内有序追加=真实业务顺序), 不再用 outbox
        # 文件行号(评审五轮P1-1: rebuild把历史动作追加到文件尾, 行号游标会把它当新动作重放)。
        rebuild_outbox(data_dir, model)
        macc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                            account_id=f"model_{model.id}")
        start_ledger_idx = len(macc.state.get("trades", []))
        if account_exists(data_dir, account_id):


            PaperAccount(data_dir, initial_cash=model.initial_capital,
                         account_id=account_id, admission=False).purge()
        acc = PaperAccount(data_dir, initial_cash=model.initial_capital, account_id=account_id)
        acc._save()
        seeded = seed_follow_account(data_dir, model, acc, last_prices or {}, macc=macc)
        # 2) 最后原子发布跟随关系(此刻账户已完整可用)
        follows[username] = {
            "model_id": model.id,
            "account_id": account_id,
            "followed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "start_ledger_idx": start_ledger_idx,
        }
        save_follows(data_dir, follows, _rev)
    return {"status": "ok", "model_id": model.id, "account_id": account_id,
            "seeded_positions": seeded}


def unfollow(data_dir, username: str) -> dict:
    with _FOLLOW_LOCK:
        follows, _rev = load_follows_for_update(data_dir)
        follows.pop(username, None)

        save_follows(data_dir, follows, _rev)
    return {"status": "ok"}


def user_follow(data_dir, username: str) -> dict | None:
    return load_follows(data_dir).get(username)


# ---------------------------------------------------------------------------
# 模型动作记录
# ---------------------------------------------------------------------------

def _actions_path(data_dir, model_id: str) -> Path:
    p = Path(data_dir) / "model_actions"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{model_id}.jsonl"


def record_action(data_dir, model_id: str, action: dict) -> None:
    '落一条模型动作到 outbox(append-only jsonl)'
    action.setdefault("action_id", uuid4().hex)
    # 按模型串行化追加: 无锁并发会**整行覆盖**(见 _ACTION_LOCKS)。权威其实是账本
    # (PaperAccount trades 写在本函数**之前**), rebuild_outbox 每次投递前都会从账本
    # 补建缺失的 action_id —— 但那是自愈兜底, 不是不加锁的理由。
    with _actions_lock(model_id):
        with _actions_path(data_dir, model_id).open("a", encoding="utf-8") as f:
            f.write(json.dumps(action, ensure_ascii=False) + "\n")
    try:    # 控制面SQLite影子写(方案B第1步, fail-open; 唯一约束防重复投递)
        from app.services.control_store import shadow_action
        shadow_action(data_dir, model_id, action)
    except Exception:
        pass


def recent_actions(data_dir, model_id: str, limit: int = 50) -> list[dict]:
    p = _actions_path(data_dir, model_id)
    if not p.exists():
        return []
    lines = p.read_text(encoding="utf-8").strip().splitlines()
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return list(reversed(out))


def auto_promote_running(store: ModelStore, data_dir, min_action_days: int = 3) -> list[str]:
    '模拟试运行模型的成交日期数达到 min_action_days 时自动上架'
    promoted: list[str] = []
    for m in store.list():
        if m.status != "running" or m.listed:
            continue

        from app.services.model_start_date import is_duplicate_model
        if is_duplicate_model(m):
            continue
        p = _actions_path(data_dir, m.id)
        if not p.exists():
            continue
        days: set[str] = set()
        try:
            with p.open(encoding="utf-8") as f:
                for ln in f:
                    try:
                        d = json.loads(ln).get("date", "")
                        if d:
                            days.add(str(d))
                    except (ValueError, TypeError):
                        continue
        except OSError:
            continue


        if m.trial_started_at:
            days = {d for d in days if d >= m.trial_started_at}
        if len(days) >= min_action_days:


            from app.services.quant_models import listable_error
            _err = listable_error(m)
            if _err:
                logger.warning("自动转正被上架闸拦下 %s(%s): %s", m.id, m.name, _err)
                continue
            m.listed = True
            m.status = "active"
            m.listed_at = datetime.now(UTC).isoformat(timespec="seconds")
            m.note = (m.note or "") + f"; {date.today()} 试运行{len(days)}个交割日自动转正上架"
            try:
                store.save(m)
            except ModelVersionConflict as e:


                logger.warning("模型 %s 自动转正时被并发修改, 本轮跳过(明日重判): %s", m.id, e)
                continue
            promoted.append(m.id)
            logger.info("模型 %s(%s) 试运行%d个交割日, 自动转正上架", m.id, m.name, len(days))
    return promoted


# ---------------------------------------------------------------------------
# 每日运行
# ---------------------------------------------------------------------------

def _last_buy_date(account: PaperAccount, code: str) -> str:
    """从交易记录找该持仓最后一次买入日期(算持有天数)。"""
    for rec in reversed(account.state.get("trades", [])):
        if rec.get("code") == code and rec.get("side") == "BUY":
            return str(rec.get("date", ""))
    return ""


def run_model_daily(
    model: QuantModel,
    *,
    data_dir,
    strategy_engine: Any,
    last_prices: dict[str, float],
    names: dict[str, str] | None = None,
    as_of: date | None = None,
    force: bool = False,
    depth_service=None,
) -> dict:
    '**盘后收盘例行**的对外入口(三个触发点: 定时调度 / 后台手动 / remote task)'
    ctx = RunContext(data_dir=data_dir, as_of=as_of or date.today(),
                     last_prices=last_prices, force=force,
                     extra={"depth_service": depth_service})
    route = DailyRoute(strategy_engine=strategy_engine, names=names)
    return ModelRuntime().run(model, ctx, route).to_dict()


class DailyRoute:


    name = "daily"
    uses_daily_marker = True     # 每模型每交易日只运作一次


    decision_audit = ("none: 日线拒绝分支散在 _buy_signals 循环里, runtime 边界只看得见"
                      "成交; 只记成交会让审计三态从诚实的 not_wired 变成撒谎的 wired")

    def __init__(self, strategy_engine: Any, names: dict[str, str] | None = None) -> None:
        self.strategy_engine = strategy_engine
        self.names = names

    def execute(self, model: QuantModel, ctx: RunContext,
                ledger: RuntimeLedger) -> RouteOutcome:
        strategy_engine = self.strategy_engine
        names = self.names
        # data_dir 不再在本方法里用: 投递搬去 runtime 出口后, 这一层只剩决策与下单意图
        target, d = ctx.as_of, ctx.trade_date
        last_prices = ctx.last_prices
        g = model.genome
        account = ledger.account
        account.settle_t1()


        if is_external_rebalance_model(model):
            # omit_model_id: 这一支的返回体历来没有 model_id, C1 不改形状(见 RouteOutcome)
            return RouteOutcome(ok=True, omit_model_id=True)

        # ---- 卖出: 持有到期 / 止损 ----
        for code, pos in list(account.state.get("positions", {}).items()):
            avail = int(pos.get("available_qty", 0))
            if avail <= 0:
                continue
            price = last_prices.get(code)
            if not price or price <= 0:
                continue
            reason = ""
            buy_d = _last_buy_date(account, code)
            if buy_d:
                try:


                    from app.services.trade_calendar import trading_days_between
                    held = trading_days_between(buy_d, target,
                                                data_dir=ctx.data_dir) - 1
                    if held >= max(1, g.holding_days):
                        reason = f"持有{held}个交易日到期"
                except ValueError:
                    pass
            if not reason and g.stop_loss is not None and pos.get("qty"):
                avg = pos.get("cost_amount", 0) / pos["qty"] if pos["qty"] else 0
                if avg > 0 and (price / avg - 1.0) <= g.stop_loss:
                    reason = f"止损({(price / avg - 1.0) * 100:.1f}%)"
            if not reason:
                continue
            # 卖前总持仓 + 卖出比例: 生成时快照持久化到动作与账本, 投递时按此比例跟单,
            # 不再从模型"最终"账户反推(评审 #6: 多笔积压时反推会把首笔误判成清仓)。
            qty_before = int(pos.get("qty", 0) or 0)
            sell_ratio = round((avail / qty_before) if qty_before > 0 else 1.0, 6)


            ledger.sell(code, price, avail, name=pos.get("name", ""), reason=reason,
                        as_of=d, at_time=close_hms(),
                        snapshot={"model_qty_before": qty_before, "sell_ratio": sell_ratio})

        # ---- 买入: 策略信号 top-N 补足仓位 ----
        # 盘中模型(intraday_news, strategy_id 非注册策略)的买入由盘中实时流处理; 日线运作
        # 只做上面的 settle+T+1卖出, 跳过会失败的日线策略信号(免"unknown strategy"噪音+空跑)。
        from app.services.quant_models import is_intraday_model
        strategy_ok = True
        if is_intraday_model(model):
            rows = []   # 盘中模型日线无信号是正常状态(其信号走实时流), 不算失败
        else:
            try:
                result = strategy_engine.run(g.strategy_id, target, params=g.params or {})
                rows = result.rows or []
            except Exception as e:
                # 策略引擎临时失败(如数据未就绪): 不是"今天没信号", 是"今天没算出来"。
                # ok=False → runtime 不写 already_ran, 恢复后同日可重试(评审R6 #4)。
                logger.info("模型 %s 策略信号获取失败(不标记已运行, 待重试): %s", model.id, e)
                rows = []
                strategy_ok = False

        held_codes = set(account.state.get("positions", {}).keys())
        slots = max(0, g.max_positions - len(held_codes))
        if slots and rows:
            self._buy_signals(model, ctx, ledger, rows=rows, held_codes=held_codes,
                              slots=slots)


        return RouteOutcome(ok=strategy_ok)

    def _buy_signals(self, model: QuantModel, ctx: RunContext, ledger: RuntimeLedger,
                     *, rows: list, held_codes: set[str], slots: int) -> None:
        """策略信号 top-N 补足仓位。拆成独立方法只为控制单函数长度, 逻辑一字未改。"""
        strategy_engine = self.strategy_engine
        names = self.names
        data_dir, d, last_prices = ctx.data_dir, ctx.trade_date, ctx.last_prices
        g = model.genome
        account = ledger.account


        from app.services.follow_engine import total_asset as _total_asset
        model_total_at_buy = _total_asset(account, last_prices) or model.initial_capital
        for row in rows:
            if slots <= 0:
                break
            code = str(row.get("symbol") or row.get("code") or "")
            if not code or code in held_codes:
                continue


            if not universe.in_tradable(code, data_dir=data_dir,
                                        capital=model.initial_capital):
                continue
            price = last_prices.get(code) or float(row.get("close") or 0)
            if not price or price <= 0:
                continue


            _cash_now = float(account.state.get("cash", 0.0))
            _equity = _total_asset(account, last_prices) or model.initial_capital
            _market_value = max(0.0, _equity - _cash_now)
            _exposure_room = _equity * g.max_exposure_pct - _market_value
            _target = _equity * g.max_exposure_pct / max(1, g.max_positions)
            budget = min(_cash_now, _exposure_room, _target)
            # 现金与暴露容量都只减不增(本方法内不卖出), 所以预算见底就是终局, 可以 break
            if budget < 1000:
                break
            # 手续费余量走 paper_account 单一真源: buy 扣的是 amount+fee, 按裸 budget
            # 下单会在 budget≈全部现金时(卖出腾坑后最常见)被"现金不足"静默拒绝。
            qty_est = min(int(budget / price // 100) * 100,
                          max_affordable_qty(_cash_now, price))


            if qty_est < 100:
                continue
            try:
                from app.services.risk_gateway import (
                    RiskGateway,
                    account_view,
                    log_rejection,
                )
                _rg = RiskGateway({"max_positions": g.max_positions})
                _res = _rg.evaluate_order(


                    account=account_view(account, total_asset=model_total_at_buy,
                                         fallback_initial=model.initial_capital),
                    positions=[{"code": c, **p_} for c, p_ in account.state.get("positions", {}).items()],
                    order={"side": "BUY", "code": code, "qty": qty_est, "price": price})
                if not _res["approved"]:
                    log_rejection(data_dir, f"model_{model.id}",
                                  {"side": "BUY", "code": code, "qty": qty_est, "price": price}, _res)
                    continue
            except Exception as _e:
                # fail-closed(评审R6 #3): 风控异常时**不下单**(自动交易不能带病放行), 跳过本单
                logger.warning("risk gateway 异常, 跳过该单(fail-closed): %s", _e)
                continue
            qty = qty_est          # 成交量 = 送过风控的那个量, 不再第二次重算
            name = str(row.get("name") or (names or {}).get(code, ""))
            buy_weight = round((price * qty) / model_total_at_buy, 6) if model_total_at_buy > 0 else 0.0


            try:
                _sname = str(strategy_engine.get(g.strategy_id).meta.get("name")
                             or g.strategy_id)
            except Exception:
                _sname = g.strategy_id
            _score = row.get("score")
            _why = f"策略[{_sname}]选股信号" + (
                f"(评分{float(_score):.0f})" if isinstance(_score, (int, float)) else "")
            res = ledger.buy(code, price, qty, name=name, reason=_why, as_of=d,
                             at_time=close_hms(),   # 同卖出: 收盘价成交 ⇒ 收盘时刻
                             snapshot={"buy_weight": buy_weight},
                             # 日线/回填显式放行前收缺失: 历史窗口首日本就没有前一日,
                             # fail-closed 会把整批买入静默清零(见 buy 的分级说明)。
                             on_missing_prev_close="allow")
            if res.get("status") == "ok":
                held_codes.add(code)
                slots -= 1


def run_all_listed(*, data_dir, store: ModelStore, strategy_engine: Any,
                   last_prices_fn, as_of: date | None = None, depth_service=None) -> dict:
    '运行所有上架模型(盘后调度或手动触发)'


    if as_of is None:
        from app.services.trade_calendar import cn_now, is_trading_day
        today = cn_now().date()
        if not is_trading_day(today):
            logger.info("盘后收盘例行跳过: %s 非交易日", today)
            return {"ran": 0, "results": [], "skipped": "非交易日"}
    from app.services.model_start_date import is_pending_start
    from app.services.price_lookup import fetch_run_prices
    from app.services.quant_models import in_trading_state, is_model_trading, listable_error
    _all = store.list()
    listed = [m for m in _all if is_model_trading(m)]


    gated = [(m, listable_error(m)) for m in _all
             if in_trading_state(m) and listable_error(m)]
    pending = [m for m in _all
               if in_trading_state(m) and not listable_error(m) and is_pending_start(m)]
    if pending:
        logger.info("待开始 %d 个模型本轮不运行, 起跑日 %s", len(pending),
                    ", ".join(f"{m.id}={m.start_date}" for m in pending))
    for _m, _why in gated:
        logger.warning("模型 %s(%s) 处于交易态但被上架闸拦下, 本轮不运行: %s",
                       _m.id, _m.name, _why)
    if not listed:
        return {"ran": 0, "results": [],
                **({"gated": [m.id for m, _ in gated]} if gated else {})}
    # 收集所有需要报价的代码(持仓 + 可能买入的信号代码在 run 内部逐个取, 先取全量持仓价)
    codes: set[str] = set()
    for m in listed:
        acc = PaperAccount(data_dir, initial_cash=m.initial_capital,
                           account_id=f"model_{m.id}")
        codes.update(acc.state.get("positions", {}).keys())
    # 唯一取价点: 取价失败时此刻还没有任何模型运行, 整轮中止(不下单、不写运行标记), 由调用方重试
    prices, extra = fetch_run_prices(last_prices_fn, codes, data_dir)
    if "aborted" in extra:
        return {"ran": 0, "results": [], **extra}
    results = []
    for m in listed:
        try:
            # 每个模型跑信号后可能需要新代码的价格 —— run 内部用 row.close 兜底
            results.append(run_model_daily(
                m, data_dir=data_dir, strategy_engine=strategy_engine,
                last_prices=prices, as_of=as_of, depth_service=depth_service))
        except Exception as e:
            logger.warning("模型 %s 运行失败: %s", m.id, e)
            results.append({"model_id": m.id, "error": str(e)})
    # 运行后自动复盘(队列#11: 从交割中总结教训)
    for m in listed:
        try:
            from app.services.model_reflection import reflect
            reflect(data_dir, m.id, m.name)
        except Exception as _e:
            logger.debug("自动复盘(reflect)跳过 %s: %s", m.id, _e)
    return {"ran": len(listed), "results": results, **extra}
