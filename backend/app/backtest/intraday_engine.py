"""按分钟行情回放外部事件，计算模拟交易、费用及净值。"""
from __future__ import annotations

import io
import json
import logging
import os
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

import polars as pl

from app.backtest.execution import DEFAULT_SLIPPAGE_BPS, slip_price, trade_fee
from app.backtest.intraday_features import attach_day_index, find_entry_bar

logger = logging.getLogger(__name__)

@dataclass
class IntradayConfig:
    initial_capital: float = 30_000.0
    max_positions: int = 3
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS
    vr_min: float | None = None
    vr_max: float | None = None
    pos_max: float | None = None
    entry_delay_bars: int = 0
    exit_mode: str = "next_open"  # next_open | next_close | stop
    take_profit: float | None = None
    stop_loss: float | None = None
    allow_gem: bool | None = None
    allow_star: bool | None = None
    categories: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.initial_capital <= 0 or self.max_positions <= 0:
            raise ValueError("模拟初始资金和最大持仓数必须为正数")
        if self.entry_delay_bars < 0:
            raise ValueError("入场延迟必须为非负数")
        if self.exit_mode not in {"next_open", "next_close", "stop"}:
            raise ValueError("未识别的盘中回测退出模式")
        if self.exit_mode == "stop":
            if self.take_profit is None or self.take_profit <= 0:
                raise ValueError("止盈幅度必须为正数")
            if self.stop_loss is None or not -1 < self.stop_loss < 0:
                raise ValueError("止损幅度必须大于 -100% 且小于 0")


@dataclass
class IntradayTrade:
    symbol: str
    entry_time: str
    entry_price: float
    exit_time: str
    exit_price: float
    shares: int
    entry_value: float   # 含费
    exit_value: float    # 净得
    pnl_amount: float
    pnl_pct: float
    exit_reason: str
    news_title: str = ""


class MinuteBars:
    """按股票惰性加载 5分钟K(zip 目录), 进程内缓存。"""

    def __init__(self, min5_dir: str) -> None:
        self.dir = min5_dir
        self._cache: dict[str, dict] = {}

    @staticmethod
    def _prefix(code: str) -> str:
        return "SH" if code.startswith("6") else ("BJ" if code[0] in "8490" else "SZ")

    def get(self, code: str) -> dict | None:
        if code in self._cache:
            return self._cache[code]
        zp = os.path.join(self.dir, f"{self._prefix(code)}.{code}.zip")
        if not os.path.exists(zp):
            self._cache[code] = None
            return None
        try:
            with zipfile.ZipFile(zp) as archive:
                content = archive.read(archive.namelist()[0]).decode("utf-8-sig")
            df = pl.read_csv(io.StringIO(content))
            df.columns = ["time", "open", "high", "low", "close", "vol", "amount"]
            df = df.with_columns(pl.col("time").str.to_datetime("%Y-%m-%d %H:%M:%S")).sort("time")
            times = df["time"].to_list()
            bars = attach_day_index(
                {"times": times, "open": df["open"].to_list(), "high": df["high"].to_list(),
                 "low": df["low"].to_list(), "close": df["close"].to_list(),
                 "vol": df["vol"].to_list()})
            # 缓存上限(内存保护): 800只后清最早
            if len(self._cache) > 800:
                self._cache.pop(next(iter(self._cache)))
            self._cache[code] = bars
            return bars
        except Exception as e:
            logger.debug("分钟K加载失败 %s: %s", code, e)
            self._cache[code] = None
            return None


def board_allowed(code: str, cfg: IntradayConfig, data_dir=None,
                  kc50: set[str] | None = None) -> bool:
    """检查市场范围和回放配置指定的板块限制。"""
    from app.services import universe
    if not universe.in_tradable(code, data_dir=data_dir,
                                capital=cfg.initial_capital, kc50=kc50):
        return False
    b = universe.board_of(code)
    if b == "gem" and cfg.allow_gem is False:
        return False
    if b == "star" and cfg.allow_star is False:
        return False
    return True


def intraday_entry_decision(code: str, b: dict | None, dt: datetime, cfg: IntradayConfig,
                            data_dir=None, kc50: set[str] | None = None) -> dict:
    """对外部事件应用市场时段、板块和分钟行情限制。"""
    from app.services.trade_calendar import is_trading_time

    if not is_trading_time(dt, data_dir=data_dir):
        return {"ok": False, "reason": "off_hours"}
    if not board_allowed(code, cfg, data_dir=data_dir, kc50=kc50):
        return {"ok": False, "reason": "board_permission"}
    entry = find_entry_bar(b, dt, cfg.entry_delay_bars, sym=code)
    if entry["ok"] and any(value is not None for value in (cfg.vr_min, cfg.vr_max, cfg.pos_max)):
        from app.services.nn_resolver import private_model_callable

        allow_entry = private_model_callable("intraday_backtest", "allow_entry")
        if not allow_entry(code, b, dt, cfg, entry):
            return {"ok": False, "reason": "factor_filter"}
    return entry


def run_intraday_backtest(events: list[dict], cfg: IntradayConfig, min5_dir: str) -> dict:
    """事件驱动盘中回测。

    events: 用户提供的事件 [{code, dt(datetime), title, category}]。
    返回 {trades, equity_curve, stats}。
    """
    bars_repo = MinuteBars(min5_dir)
    cash = cfg.initial_capital
    positions: dict[str, dict] = {}     # code -> {shares, entry_*, day}
    trades: list[IntradayTrade] = []
    rejected = defaultdict(int)

    # 事件按时间排序; 出场在事件循环外按日推进(简化: 逐事件处理时先结算到期持仓)
    events = sorted(
        (event for event in events if not cfg.categories or event.get("category") in cfg.categories),
        key=lambda event: event["dt"],
    )

    def settle_positions(now: datetime) -> None:
        """结算所有到了出场时点的持仓(T+1: 次日)。"""
        nonlocal cash
        for code in list(positions.keys()):
            pos = positions[code]
            b = bars_repo.get(code)
            if not b:
                continue
            d0 = pos["day"]
            days = b["days"]
            p = days.index(d0) if d0 in days else -1
            if p < 0 or p + 1 >= len(days):
                continue
            nxt_day = days[p + 1]
            nxt = b["day_idx"][nxt_day]
            # 只有当前时间已越过出场时点才结算
            exit_i = None
            reason = cfg.exit_mode
            if cfg.exit_mode == "next_open":
                exit_i, px = nxt[0], b["open"][nxt[0]]
            elif cfg.exit_mode == "next_close":
                exit_i, px = nxt[-1], b["close"][nxt[-1]]
            else:  # stop: 次日盘中止盈损, 否则尾盘
                exit_i, px, reason = nxt[-1], b["close"][nxt[-1]], "eod"
                entry = pos["entry_price"]
                for k in nxt:
                    if b["high"][k] / entry - 1 >= cfg.take_profit:
                        exit_i, px, reason = k, entry * (1 + cfg.take_profit), "take_profit"
                        break
                    if b["low"][k] / entry - 1 <= cfg.stop_loss:
                        exit_i, px, reason = k, entry * (1 + cfg.stop_loss), "stop_loss"
                        break
            if b["times"][exit_i] > now:
                continue   # 还没到出场时间
            sell_px = slip_price(px, "SELL", cfg.slippage_bps)
            amt = pos["shares"] * sell_px
            exit_value = amt - trade_fee(amt, "SELL")
            cash += exit_value
            trades.append(IntradayTrade(
                symbol=code, entry_time=str(pos["entry_time"])[:16],
                entry_price=round(pos["entry_price"], 3),
                exit_time=str(b["times"][exit_i])[:16], exit_price=round(sell_px, 3),
                shares=pos["shares"], entry_value=round(pos["entry_value"], 2),
                exit_value=round(exit_value, 2),
                pnl_amount=round(exit_value - pos["entry_value"], 2),
                pnl_pct=round(exit_value / pos["entry_value"] - 1, 5),
                exit_reason=reason, news_title=pos.get("title", "")))
            del positions[code]

    for ev in events:
        code, dt = ev["code"], ev["dt"]
        settle_positions(dt)
        if len(positions) >= cfg.max_positions or code in positions:
            rejected["slots_or_dup"] += 1
            continue
        b = bars_repo.get(code)
        dec = intraday_entry_decision(code, b, dt, cfg)
        if not dec["ok"]:
            rejected[dec["reason"]] += 1
            continue
        raw_px = dec["entry_price"]
        buy_px = slip_price(raw_px, "BUY", cfg.slippage_bps)
        alloc = min(cash, cfg.initial_capital / cfg.max_positions)
        shares = int(alloc / buy_px // 100) * 100
        while shares >= 100:
            amount = shares * buy_px
            entry_value = amount + trade_fee(amount, "BUY")
            if entry_value <= alloc:
                break
            shares -= 100
        if shares < 100:
            rejected["cash"] += 1
            continue
        cash -= entry_value
        positions[code] = {"shares": shares, "entry_price": buy_px, "entry_value": entry_value,
                           "entry_time": b["times"][dec["entry_i"]], "day": dt.date(),
                           "title": ev.get("title", "")}

    # 收尾: 结算全部
    settle_positions(datetime(2099, 1, 1))
    for code, pos in positions.items():   # 无次日数据的按入场价平(不计盈亏)
        cash += pos["entry_value"]

    # 净值曲线(按交割日聚合)
    curve, equity = [], cfg.initial_capital
    for t in sorted(trades, key=lambda x: x.exit_time):
        equity += t.pnl_amount
        curve.append({"date": t.exit_time[:10], "equity": round(equity, 2)})
    rets = [t.pnl_pct for t in trades]
    n = len(rets)
    # 从净值曲线(按交割日聚合)补算 sharpe/max_drawdown, 与其他引擎同口径 ——
    # 曾漏算这两项 → 盘中模型 sharpe/回撤恒0, 前端看似"没数据"(实则有曲线有收益)。
    _daily: dict[str, float] = {}
    for _p in curve:
        _daily[_p["date"]] = _p["equity"]
    _eq = [_daily[k] for k in sorted(_daily)]
    _dr = [_eq[i] / _eq[i - 1] - 1 for i in range(1, len(_eq)) if _eq[i - 1]]
    if len(_dr) >= 2:
        _mean = sum(_dr) / len(_dr)
        _sd = (sum((r - _mean) ** 2 for r in _dr) / len(_dr)) ** 0.5
        _sharpe = round(_mean / _sd * (252 ** 0.5), 2) if _sd > 0 else 0.0
    else:
        _sharpe = 0.0
    _peak, _mdd = (_eq[0] if _eq else 0.0), 0.0
    for _v in _eq:
        _peak = max(_peak, _v)
        if _peak > 0:
            _mdd = min(_mdd, _v / _peak - 1)
    stats = {
        "n_trades": n,
        "total_return": round(equity / cfg.initial_capital - 1, 5),
        "sharpe": _sharpe,
        "max_drawdown": round(_mdd, 4),
        "win_rate": round(sum(1 for r in rets if r > 0) / n, 4) if n else 0.0,
        "avg_pnl_pct": round(sum(rets) / n, 5) if n else 0.0,
        "rejected": dict(rejected),
    }
    return {"trades": [t.__dict__ for t in trades], "equity_curve": curve, "stats": stats}


def load_news_events(jsonl_path: str, *, sentiment: str | None = None) -> list[dict]:
    """从用户的结构化新闻记录读取事件，可按情绪标签筛选。"""
    events = []
    with open(jsonl_path, encoding="utf-8") as source:
        for line in source:
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("codes"), list):
                    continue
                if sentiment is not None and row.get("sentiment") != sentiment:
                    continue
                time = datetime.strptime(row["time"][:19], "%Y-%m-%d %H:%M:%S")
            except (KeyError, TypeError, ValueError):
                continue
            for symbol in row["codes"]:
                if not isinstance(symbol, str):
                    continue
                code = symbol.strip()
                if len(code) == 6 and code.isascii() and code.isdigit():
                    events.append({"code": code, "dt": time, "title": row.get("title", ""),
                                   "category": row.get("category", "")})
    return events
