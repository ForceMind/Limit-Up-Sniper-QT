"""Market bar snapshots and simulated target-portfolio rebalancing."""
from __future__ import annotations

import base64
import io
import logging
import math
import threading
from datetime import datetime

from app.services.model_runtime import RouteOutcome
from app.services.nn_resolver import private_model_callable, private_models_enabled

logger = logging.getLogger(__name__)

FETCH_CHUNK = 200

_FETCH_STATE = {"running": False, "status": "idle", "generation": 0,
                "generation_id": "", "error": "", "finished_at": "", "date": ""}
_FETCH_LOCK = threading.Lock()


def _fetch_state_for_today() -> dict:
    from datetime import date as _d
    st = dict(_FETCH_STATE)
    if st.get("date") and st["date"] != _d.today().isoformat():
        return {**st, "status": "idle", "generation_id": "", "error": ""}
    return st


def _finish_fetch(status: str, error: str = "", generation_id: str = "") -> None:
    now = datetime.now()
    with _FETCH_LOCK:
        _FETCH_STATE.update(running=False, status=status, error=error[:200],
                            finished_at=now.isoformat(timespec="seconds"),
                            date=now.date().isoformat())
        if generation_id:
            _FETCH_STATE["generation_id"] = generation_id


def _today_min5_path(data_dir):
    from pathlib import Path
    return Path(data_dir) / "today_min5.parquet"


def start_fetch_today_min5(repo, provider, data_dir, *, sleep=None) -> dict:
    with _FETCH_LOCK:
        if _FETCH_STATE["running"]:
            return {"status": "already_running"}
        _FETCH_STATE.update(running=True, status="running", error="",
                            generation=int(_FETCH_STATE["generation"]) + 1)

    def _worker():
        import polars as pl

        from app.services import bar_nn_archive as _arc
        try:
            symbols, pool_note = _arc.archive_symbol_pool(repo)
            today = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)

            cutoff = datetime.now()
            big, fails = _arc.fetch_symbols(provider, symbols, today, cutoff, FETCH_CHUNK, sleep=sleep,
                                       label="当日", log_prefix="today_min5", min_coverage=0.8,
                                       retry_budget_s=_arc.TODAY_RETRY_BUDGET_S)
            if big is not None:

                cut_s = cutoff.strftime("%Y-%m-%d %H:%M:%S")
                big = big.filter(pl.col("datetime").cast(pl.Utf8) <= cut_s)

                cov = big["symbol"].n_unique() / max(1, len(symbols))
                if cov < 0.8:
                    logger.warning("today_min5 覆盖率%.0f%%<80%%(仍失败%d只), 拒绝发布", cov * 100, fails)
                    _finish_fetch("failed", f"覆盖率{cov * 100:.0f}%<80%(仍失败{fails}只)")
                    return
                from app.services.artifact_publisher import publish_parquet
                res = publish_parquet(_today_min5_path(data_dir), big, manifest={
                    "cutoff": cut_s, "coverage": round(cov, 4),
                    "expected_symbols": len(symbols),
                    "actual_symbols": big["symbol"].n_unique(), "symbol_pool": pool_note})
                if res.get("status") != "ok":
                    _finish_fetch("failed", f"发布被拒: {res.get('reason', '')}")
                    return
                logger.info("today_min5 就绪: %d 行, 覆盖%.0f%%, 仍失败 %d 只",
                            big.height, cov * 100, fails)
                _finish_fetch("succeeded", generation_id=res.get("generation_id", ""))
            else:
                logger.warning("today_min5 无数据(仍失败 %d 只)", fails)
                _finish_fetch("failed", f"全市场无数据(仍失败{fails}只)")
        except Exception as e:
            logger.warning("fetch_today_min5 worker 异常: %s", e)
            _finish_fetch("failed", f"worker异常: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "note": "~2分钟后调 get_today_min5 取结果"}

_BACKFILL_STATE = {"running": False, "progress": "", "result": {}, "pool": ""}


def backfill_history_bars(repo, provider, data_dir, need: int = 5, *, days=None, deadline=None) -> dict:
    from pathlib import Path
    with _FETCH_LOCK:
        if _BACKFILL_STATE["running"]:
            return {"status": "already_running", "progress": _BACKFILL_STATE["progress"]}
        _BACKFILL_STATE.update(running=True, progress="", result={}, pool="")

    bdir = Path(data_dir) / "barnn"
    bdir.mkdir(parents=True, exist_ok=True)

    def _worker():
        from app.services import bar_nn_archive as arc
        from app.services.trade_calendar import is_trading_day
        try:
            todo = list(days) if days is not None else arc.missing_days(bdir, need, is_trading_day)
            if not todo:
                logger.info("barnn backfill: 归档已足量, 无需补")
                return
            symbols, _BACKFILL_STATE["pool"] = arc.archive_symbol_pool(repo)

            def _progress(msg: str) -> None:
                _BACKFILL_STATE["progress"] = msg
            res = arc.backfill_days(bdir, provider, symbols, todo, FETCH_CHUNK, progress=_progress,
                                    deadline=deadline)
            _BACKFILL_STATE["result"] = res
            logger.info("barnn backfill 完成(%s): %s; 现有归档 %d 份", _BACKFILL_STATE["pool"], res,
                        len(list(bdir.glob("bars_*.parquet"))))
        except Exception as e:
            logger.warning("barnn backfill worker 异常: %s", e)
            _BACKFILL_STATE["result"] = {"回补线程异常": str(e)[:200]}
        finally:
            with _FETCH_LOCK:
                _BACKFILL_STATE["running"] = False
                _BACKFILL_STATE["progress"] = "done"

    threading.Thread(target=_worker, daemon=True).start()
    return {"status": "started", "need": need,
            "note": "后台逐日拉取(~60分钟/日), 进度看系统日志(关键词 barnn backfill)"}


def today_min5_freshness(data_dir, now: datetime | None = None) -> dict:
    import polars as pl

    from app.services.artifact_publisher import read_manifest
    p = _today_min5_path(data_dir)
    st = _fetch_state_for_today()
    if st["running"]:
        return {"status": "pending", "note": "拉取进行中"}
    if not p.exists():
        return {"status": "not_found", "note": "先调 fetch_today_min5"}
    if st["status"] == "failed":

        return {"status": "stale_failed_fetch", "fetch_error": st["error"],
                "finished_at": st["finished_at"],
                "note": "本轮拉取失败, 拒绝用上一轮旧截面打分"}
    try:
        df = pl.read_parquet(p)
        latest = str(df["datetime"].max())[:10]
        if latest != (now or datetime.now()).date().isoformat():
            return {"status": "stale_today_bar", "data_date": latest,
                    "note": "文件非当日(非交易日或未重新拉取)"}
        mf = read_manifest(p)
        if st["status"] == "succeeded" and st["generation_id"] \
                and mf.get("generation_id") != st["generation_id"]:
            return {"status": "stale_generation", "expected": st["generation_id"],
                    "actual": mf.get("generation_id", ""),
                    "note": "产物代际与本轮拉取不符(文件被别的进程/轮次覆盖)"}
        return {"status": "ok", "data_date": latest, "rows": df.height,
                "cutoff": str(df["datetime"].max())[:19],
                "generation_id": mf.get("generation_id", ""),
                "fetch_status": st["status"], "manifest": mf}
    except Exception as e:
        return {"status": "error", "note": str(e)[:120]}


def read_today_min5(data_dir) -> dict:
    import polars as pl
    fresh = today_min5_freshness(data_dir)
    if fresh["status"] != "ok":

        if fresh["status"] == "stale_today_bar":
            return {**fresh, "status": "stale"}
        return fresh
    try:
        df = pl.read_parquet(_today_min5_path(data_dir))
        buf = io.BytesIO()
        df.write_parquet(buf)
        return {**fresh,
                "parquet_b64": base64.b64encode(buf.getvalue()).decode("ascii")}
    except Exception as e:
        return {"status": "error", "note": str(e)[:120]}


def fetch_state() -> dict:
    st = _fetch_state_for_today()
    st.pop("running", None)
    return {"running": _FETCH_STATE["running"], **st,
            "raw_status": _FETCH_STATE["status"], "raw_date": _FETCH_STATE["date"]}


def effective_slots(in_rank: int, exposure: float) -> int:
    if private_models_enabled():
        return private_model_callable("bar_nn_live", "effective_slots")(in_rank, exposure)
    return math.floor(in_rank * min(1.0, max(0.0, exposure)) + 0.5)


def _ticker(code: str) -> str:
    """Use the six-digit code shared by quotes and simulated holdings."""
    left, dot, right = code.strip().upper().partition(".")
    return right if dot and not left.isdigit() else left


def _trade_price(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value) and value > 0:
            return float(value)
    return 0.0


class ExternalRebalanceRoute:
    """Apply caller-selected targets to a simulated account."""

    name = "external_rebalance"
    uses_daily_marker = False
    decision_audit = "none: 调仓目标由调用方提交，成交由模拟账本记录"

    def __init__(self, targets: list[str], exposure: float, untradable: set,
                 prev_closes: dict[str, float]) -> None:
        self.targets = targets
        self.exposure = exposure
        self.untradable = untradable
        self.prev_closes = prev_closes
        self.sold = 0
        self.bought = 0
        self.skips: dict[str, int] = {}
        self.outcome_by_code: dict[str, str] = {}
        self.held_codes: list[str] = []
        self.cash = 0.0
        self.disclosure: dict = {}

    def _skip(self, code: str, reason: str) -> None:
        self.outcome_by_code[code] = reason
        self.skips[reason] = self.skips.get(reason, 0) + 1

    def execute(self, model, ctx, ledger) -> RouteOutcome:
        from app.services.exposure_disclosure import build, mark_positions
        from app.services.index_sources import UNTRADABLE_REASON
        from app.services.paper_account import fee_detail
        from app.services.risk_gateway import RiskGateway, account_view, log_rejection, rejected_codes
        from app.services.trade_calendar import cn_now

        acc = ledger.account
        prices = ctx.last_prices
        acc.settle_t1()
        held = acc.state.get("positions", {})
        for code in held:
            ticker = _ticker(code)
            if ticker in prices:
                prices[code] = prices[ticker]
        position_limit = int(model.genome.max_positions)
        risk = RiskGateway({"max_positions": position_limit})
        single_cap = float(risk.rules["max_single_position_pct"])
        selected = self.targets[:position_limit]
        for code in self.targets[position_limit:]:
            self._skip(code, "超过模型持仓数上限")

        exposure = min(self.exposure, float(model.genome.max_exposure_pct))
        total = float(acc.state["cash"]) + mark_positions(held, prices)["market_value"]
        compound = model.genome.position_sizing == "compound"
        base = total if compound else min(total, model.initial_capital)
        slots = model.genome.params.get("in_rank")
        if slots is not None:
            if type(slots) is not int or slots <= 0:
                raise ValueError("持仓名额必须为正整数")
            base = total if compound else model.initial_capital
        quota = min(position_limit, effective_slots(slots, exposure)) if slots else len(selected)
        budget = max(0.0, base * exposure)
        per_target = min(budget / len(selected), total * single_cap) if selected else 0.0
        if slots:
            per_target = min(base / slots, total * single_cap)
            budget = min(quota * per_target, base * model.genome.max_exposure_pct)
        desired: dict[str, int] = {}
        for code in selected:
            px = _trade_price(prices.get(code))
            if code in self.untradable:
                self._skip(code, UNTRADABLE_REASON)
            elif not px:
                self._skip(code, "无价")
            else:
                desired[code] = int(per_target / (px * 100)) * 100

        selected_set = set(selected)
        remaining = dict(desired)
        for code, pos in list(held.items()):
            ticker = _ticker(code)
            if ticker in selected_set and ticker not in desired:
                continue
            current_qty = int(pos["qty"])
            retain = min(current_qty, remaining.get(ticker, 0))
            if ticker in remaining:
                remaining[ticker] -= retain
            excess = current_qty - retain
            if excess <= 0:
                continue
            px = _trade_price(prices.get(code))
            sell_qty = min(int(pos.get("available_qty", 0)), excess)
            if ticker in self.untradable:
                self._skip(ticker, UNTRADABLE_REASON)
                continue
            if not px:
                self._skip(code, "无价")
                continue
            if sell_qty <= 0:
                self._skip(code, "T+1未解锁")
                continue
            reason = "模拟调仓：降低持仓至目标"
            result = ledger.sell(
                code, px, sell_qty, name=pos.get("name", ""), reason=reason,
                as_of=ctx.trade_date, at_time=cn_now().strftime("%H:%M:%S"), time_first=True,
                snapshot={"reason": reason, "sell_ratio": round(sell_qty / current_qty, 6),
                          "model_qty_before": current_qty},
            )
            if result.get("status") == "ok":
                self.sold += 1
                self.outcome_by_code[code] = ""
            else:
                self._skip(code, str(result.get("reason") or "账本拒单"))

        for ticker, target_qty in desired.items():
            positions = acc.state.get("positions", {})
            ticker_positions = {key: pos for key, pos in positions.items() if _ticker(key) == ticker}
            missing_qty = target_qty - sum(int(pos.get("qty", 0)) for pos in ticker_positions.values())
            if missing_qty < 100:
                if target_qty == 0 and not ticker_positions and per_target > 0:
                    self._skip(ticker, "目标金额不足一手")
                continue
            if slots and not ticker_positions and len({_ticker(k) for k in positions}) >= quota:
                self._skip(ticker, "降仓只数上限")
                continue
            code = ticker if ticker in ticker_positions else next(iter(ticker_positions), ticker)
            px = prices[ticker]
            cash = float(acc.state["cash"])
            marks = mark_positions(positions, prices)
            if marks["unpriced_codes"]:
                self._skip(code, "存在未知持仓市值，未增加仓位")
                continue
            invested = marks["market_value"]
            total = cash + invested
            held_cost = sum(float(pos.get("cost_amount", 0)) for pos in ticker_positions.values())
            room = max(0.0, min(cash, budget - invested, total * single_cap - held_cost))
            qty = min(missing_qty // 100, int(room / (px * 100))) * 100
            while qty > 0:
                amount = px * qty
                if amount + fee_detail("BUY", amount)["total"] <= cash:
                    break
                qty -= 100
            if qty <= 0:
                self._skip(code, "可用预算不足一手")
                continue
            order = {"side": "BUY", "code": code, "qty": qty, "price": px}
            verdict = risk.evaluate_order(
                account=account_view(acc, total_asset=total, fallback_initial=model.initial_capital),
                positions=[{"code": c, **p} for c, p in positions.items()], order=order,
            )
            if not verdict["approved"]:
                log_rejection(ctx.data_dir, f"model_{model.id}", order, verdict)
                reason = ("最低佣金摊薄过高"
                          if "min_fee_drag" in rejected_codes(verdict) else "风控拒单")
                self._skip(code, reason)
                continue
            reason = "模拟调仓：增加持仓至目标"
            result = ledger.buy(
                code, px, qty, reason=reason, as_of=ctx.trade_date,
                at_time=cn_now().strftime("%H:%M:%S"), time_first=True,
                snapshot={"reason": reason, "buy_weight": round(qty * px / max(total, 1.0), 6)},
                prev_close_hint=self.prev_closes.get(ticker),
            )
            if result.get("status") == "ok":
                self.bought += 1
                self.outcome_by_code[code] = ""
            else:
                self._skip(code, str(result.get("reason") or "账本拒单"))

        self.held_codes = sorted(acc.state.get("positions", {}))
        self.cash = round(float(acc.state["cash"]), 2)
        try:
            self.disclosure = {"available": True, **build(
                exposure=exposure, in_rank=slots, n_eff=quota, slot_budget=per_target,
                base_capital=base, base_capital_source="compound_equity" if compound else ("initial_capital" if slots else "manual"),
                positions=acc.state.get("positions", {}), prices=prices, basis="as_executed",
            )}
            if not compound and not slots:
                self.disclosure["base_capital_source_cn"] = "初始本金与当前净值中的较小值"
            if not slots:
                self.disclosure["nominal"].update(
                    role="manual_target", role_cn="目标组合受模型敞口与单票上限约束")
            if self.disclosure["nominal"]["cap"] <= 0:
                self.disclosure["actual_over_nominal_reason"] = "本次目标金额为零"
        except (TypeError, ValueError, ArithmeticError):
            logger.warning("模拟调仓的持仓披露不可用", exc_info=True)
            self.disclosure = {"available": False, "reason": "持仓披露不可用"}
        return RouteOutcome()


def rebalance_to_targets(data_dir, model, targets: list[dict], prices: dict[str, float],
                         as_of: str, exposure: float = 1.0,
                         untradable: set | None = None, depth_service=None,
                         prev_closes: dict[str, float] | None = None, *,
                         allow_history: bool = False) -> dict:
    """Submit target codes to a simulated account."""
    from datetime import date

    from app.services.paper_account import normalize_as_of, validate_order

    date_ok, day = normalize_as_of(as_of, allow_history=allow_history is True)
    if not date_ok or date.fromisoformat(day).isoformat() != day:
        raise ValueError("模拟调仓日期无效")

    if private_models_enabled():
        operation = private_model_callable("bar_nn_live", "rebalance_to_targets")
        return operation(data_dir, model, targets, prices, day, exposure=exposure,
                         untradable=untradable, depth_service=depth_service,
                         prev_closes=prev_closes)

    from app.services.model_runtime import ModelRuntime, RunContext
    codes = []
    for target in targets:
        valid, reason, code = validate_order(target.get("code", ""), 1.0, 100, "BUY")
        if not valid:
            raise ValueError(reason)
        codes.append(_ticker(code))
    limit = model.genome.max_positions
    ratios = (exposure, model.genome.max_exposure_pct)
    if type(limit) is not int or limit < 0:
        raise ValueError("持仓数上限必须是非负整数")
    if not all(type(value) in (int, float) and 0.0 <= value <= 1.0 for value in ratios):
        raise ValueError("模拟调仓敞口必须介于 0 和 1 之间")

    route = ExternalRebalanceRoute(
        list(dict.fromkeys(codes)), exposure, {_ticker(code) for code in (untradable or ())},
        {_ticker(code): close for code, close in (prev_closes or {}).items()},
    )
    ctx = RunContext(data_dir=data_dir, as_of=date.fromisoformat(day), last_prices={
        _ticker(code): px for code, px in prices.items() if _trade_price(px)
    }, extra={"depth_service": depth_service})
    result = ModelRuntime().run(model, ctx, route)
    follow = result.follow_result
    return {"sold": route.sold, "bought": route.bought, "skips": route.skips,
            "positions": len(route.held_codes), "cash": route.cash,
            "outcome_by_code": route.outcome_by_code, "held_codes": route.held_codes,
            "exposure_disclosure": route.disclosure,
            "followers": follow.get("followers", 0), "delivered": follow.get("delivered", 0)}
