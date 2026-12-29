'ModelRuntime'
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol
from uuid import uuid4

from app.services.paper_account import PaperAccount

logger = logging.getLogger(__name__)


_RUN_LOCKS: dict[str, threading.Lock] = {}
_RUN_REGISTRY_LOCK = threading.Lock()


def model_run_lock(model_id: str) -> threading.Lock:
    with _RUN_REGISTRY_LOCK:
        lk = _RUN_LOCKS.get(model_id)
        if lk is None:
            lk = threading.Lock()
            _RUN_LOCKS[model_id] = lk
        return lk


@dataclass
class RunContext:
    '一轮运行的**路径无关**输入'
    data_dir: Any
    as_of: date
    last_prices: dict[str, float]
    force: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def trade_date(self) -> str:
        return self.as_of.isoformat()


@dataclass
class RouteOutcome:
    """Route 执行完的结论(成交明细由 RuntimeLedger 收集, 不用 Route 自己攒)。"""
    # 策略是否成功算出。False → **不写运作标记**, 恢复后同日可重试(评审R6 #4):
    # "今天没算出来"和"今天没信号"是两回事, 混淆会让模型白白丢一天。
    ok: bool = True
    # ⚠️ 历史包袱: external_rebalance 分支的返回体一直没有 model_id 字段。C1 的硬约束是
    # 行为不变(历史演练逐字段比对), 所以原样保留; 要补齐得单独一批并核对前端调用方。
    omit_model_id: bool = False


@dataclass
class RunResult:
    model_id: str
    actions: list[dict]
    account: dict
    strategy_ok: bool = True
    skipped: str | None = None
    omit_model_id: bool = False


    follow_result: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """迁移前的返回形状, 逐字段保持(三个入口 + 前端都在读它)。"""
        out: dict[str, Any] = {}
        if not self.omit_model_id:
            out["model_id"] = self.model_id
        out["actions"] = self.actions
        out["account"] = self.account
        if self.skipped is not None:
            out["skipped"] = self.skipped
        else:
            out["strategy_ok"] = self.strategy_ok
        return out


class ModelRoute(Protocol):
    """一条模型执行路径(日线 / 盘中 / 外部调仓)。

    Route 只负责**决策与下单意图**; 锁、幂等、标记、结果组装都归 runtime。
    """
    name: str
    # 是否受"每模型每交易日只运作一次"约束。日线=True; 盘中每 tick 都跑=False。
    uses_daily_marker: bool
    # 跟随投递豁免。**默认 None = 投递** —— 判据是"新写的 Route 什么都不做会怎样",
    # 什么都不做就自动投递, 才不会重演 external_rebalance 跳过 deliver 那起断链。
    # 确实不该投递的路径写上理由字符串(一次能在 review 里被看见的声明), 不许默默不调。
    skip_follow_delivery: str | None = None


    decision_audit: str

    def execute(self, model, ctx: RunContext, ledger: RuntimeLedger) -> RouteOutcome:
        ...


class RuntimeLedger:
    '账户下单的**唯一出口**: 账本成交 + outbox 动作在这里成对发生'

    def __init__(self, data_dir, model, account: PaperAccount,
                 depth_service=None) -> None:
        self.data_dir = data_dir
        self.model = model
        self.account = account


        self._depth_service = depth_service
        self.actions: list[dict] = []
        self._prev_close_cache: dict[str, dict[str, float]] = {}   # {as_of: {code: 昨收}}

    def _prev_close(self, code: str, as_of: str,
                    hint: float | None = None) -> tuple[float, str]:
        '该标的在 `as_of` **之前**最后一个交易日的收盘价 **+ 来源标记**'
        day = self._prev_close_cache.get(as_of)
        if day is None:
            day = {}
            self._prev_close_cache[as_of] = day
        # 只缓存**取到值**的结果: 没取到时下一单可能带着 hint 进来(不同调用方手上的
        # 数据不同), 把失败也缓存住会让 hint 永远没机会生效。
        cached = day.get(code)
        if cached and cached[0] > 0:
            return cached
        from app.services.price_lookup import resolve_prev_close
        # 一次只查一只: 调用点是逐单的, 且命中后进缓存; 批量预取要改各路径签名,
        # 收益不抵(一轮至多几只)。
        got = resolve_prev_close(self.data_dir, code, as_of, hint=hint)
        if got[0] <= 0:
            logger.warning("涨停闸取不到前收(来源=%s), 该单无判据: %s %s(as_of=%s)",
                           got[1], self.model.id, code, as_of)
        day[code] = got
        return got

    def buy(self, code: str, price: float, qty: int, *, name: str = "",
            reason: str = "", as_of: str, snapshot: dict | None = None,
            at_time: str = "", time_first: bool = False,
            prev_close_hint: float | None = None,
            on_missing_prev_close: str = "reject") -> dict:


        prev_close, pc_source = self._prev_close(code, as_of, prev_close_hint)
        if prev_close <= 0 and on_missing_prev_close != "allow":
            logger.warning("前收缺失拒单(来源=%s) %s %s @%s", pc_source, self.model.id, code, price)
            return {"status": "rejected",
                    "reason": "前收缺失, 涨停闸无判据(拒绝盲下单)",
                    "terminal": False,      # 数据可恢复 ⇒ 可重试, 不是永久失败
                    "code": code, "price": price, "prev_close_source": pc_source}
        from app.services.limit_rules import check_buy
        gate = check_buy(code, price, prev_close)
        if not gate["allow"]:
            logger.info("涨停拒单 %s %s @%s: %s", self.model.id, code, price, gate["reason"])
            return {"status": "rejected", "reason": gate["reason"],
                    "at_limit": True, "code": code, "price": price,
                    "prev_close_source": pc_source}
        return self._place("BUY", code, price, qty, name=name, reason=reason,
                           as_of=as_of, snapshot=snapshot, at_time=at_time,
                           time_first=time_first,
                           forensics=self._forensics("BUY", code, price, as_of, gate))

    def sell(self, code: str, price: float, qty: int, *, name: str = "",
             reason: str = "", as_of: str, snapshot: dict | None = None,
             at_time: str = "", time_first: bool = False) -> dict:


        return self._place("SELL", code, price, qty, name=name, reason=reason,
                           as_of=as_of, snapshot=snapshot, at_time=at_time,
                           time_first=time_first,
                           forensics=self._forensics("SELL", code, price, as_of))

    def _forensics(self, side: str, code: str, price: float, as_of: str,
                   gate: dict | None = None) -> dict:

        from app.services.limit_rules import is_at_limit_down, limit_line
        prev_close, pc_source = self._prev_close(code, as_of)
        ev: dict = {"prev_close": prev_close or None, "prev_close_source": pc_source,
                    "limit_line": round(limit_line(code), 4)}
        if prev_close > 0:
            ev["chg"] = round(price / prev_close - 1, 6)


            ev["at_limit_down"] = is_at_limit_down(price, prev_close, code)
        if gate is not None:
            ev["verdict"] = "allow" if gate.get("allow") else "reject"
            if gate.get("reason"):
                ev["gate_reason"] = gate["reason"]
        out: dict = {"gate": ev, "side": side}
        svc = self._depth_service
        if svc is not None:
            try:
                out["depth"] = svc.snapshot_for_audit(code)
            except Exception as e:      # 取证绝不阻断交易
                out["depth"] = {"source": "unavailable", "error": str(e)[:120]}
        else:
            out["depth"] = {"source": "unavailable", "error": "无 depth_service(未注入)"}
        return out

    def _place(self, side: str, code: str, price: float, qty: int, *, name: str,
               reason: str, as_of: str, snapshot: dict | None,
               at_time: str = "", time_first: bool = False,
               forensics: dict | None = None) -> dict:
        'snapshot: 跟单快照(买 buy_weight / 卖 model_qty_before+sell_ratio)'
        aid = uuid4().hex


        if side == "BUY":
            res = self.account.buy(code, price, qty, name=name, as_of=as_of,
                                   source_action_id=aid, meta=snapshot, at_time=at_time,
                                   allow_history=True)
        else:
            res = self.account.sell(code, price, qty, as_of=as_of,
                                    source_action_id=aid, meta=snapshot, at_time=at_time,
                                    allow_history=True)
        if res.get("status") != "ok":
            return res


        if forensics:
            try:
                from app.services import trade_forensics
                trade_forensics.record(self.data_dir, self.model.id, aid,
                                       {"code": code, "price": price, "qty": qty,
                                        "as_of": as_of, **forensics})
            except Exception as _e:


                logger.warning("成交取证落盘失败(已忽略, 不阻断交易): %r", _e)
        action = {"date": as_of, "side": side, "code": code, "name": name,
                  "price": price, "qty": qty, "reason": reason, "action_id": aid}
        if at_time and time_first:
            action["time"] = at_time
        if snapshot:
            action.update(snapshot)
        if at_time and not time_first:
            action["time"] = at_time
        self.actions.append(action)
        # outbox 落盘函数留在 model_runner.record_action(C4 定案, 见模块头③):
        # **新动作的唯一产生点是这里**, 另一个调用方只有崩溃自愈的 rebuild_outbox。
        from app.services.model_runner import record_action
        record_action(self.data_dir, self.model.id, action)
        return res


class ModelRuntime:
    """模型执行入口。`run(model, ctx, route)` 是三条路径未来共同的那一个口子。"""

    def account_for(self, model, ctx: RunContext) -> PaperAccount:

        return PaperAccount(ctx.data_dir, initial_cash=model.initial_capital,
                            account_id=f"model_{model.id}")

    def _deliver_follows(self, model, ctx: RunContext, route: ModelRoute) -> dict:
        '运行出口: 把模型 outbox 里未投递的动作联动到跟随者(Phase C5)'
        skip = getattr(route, "skip_follow_delivery", None)
        if skip:
            logger.debug("模型 %s 路径 %s 显式豁免跟随投递: %s", model.id, route.name, skip)
            return {}
        try:
            from app.services.follow_engine import deliver_pending_actions
            return deliver_pending_actions(ctx.data_dir, model, ctx.last_prices,
                                           as_of=ctx.trade_date) or {}
        except Exception as e:
            logger.warning("跟随投递失败(下次运行会重试, outbox不丢): %s", e)
            return {}

    def run(self, model, ctx: RunContext, route: ModelRoute) -> RunResult:
        from app.services.model_runner import _mark_ran, already_ran

        # 1) 持锁: 整轮串行化(并发到达时先到者跑, 后到者见标记 no-op)
        with model_run_lock(model.id):
            # 2) 准入: 每交易日幂等。force 仅供显式重跑(三个入口都不传)。
            if (route.uses_daily_marker and not ctx.force
                    and already_ran(ctx.data_dir, model.id, ctx.trade_date)):
                acc = self.account_for(model, ctx)
                return RunResult(model_id=model.id, actions=[],
                                 account=acc.snapshot(ctx.last_prices),
                                 skipped="already_ran")
            account = self.account_for(model, ctx)


            ledger = RuntimeLedger(ctx.data_dir, model, account,
                                   depth_service=(ctx.extra or {}).get("depth_service"))
            outcome = route.execute(model, ctx, ledger)
            # 4) 跟随投递: 运行出口统一触发, Route 无从跳过(C5, 见 _deliver_follows)。
            #    位置=execute 之后、快照之前, 与迁移前 DailyRoute 末尾那一调用逐字等价
            #    (投递不碰模型账户内存态, 只读账本定序 + 写跟随者账户)。
            follow = self._deliver_follows(model, ctx, route)
            snap = account.snapshot(ctx.last_prices)
            # 5) 运作标记: 只在策略成功算出时写(评审R6 #4)
            if route.uses_daily_marker and outcome.ok:
                _mark_ran(ctx.data_dir, model.id, ctx.trade_date)
            return RunResult(model_id=model.id, actions=ledger.actions, account=snap,
                             strategy_ok=outcome.ok, omit_model_id=outcome.omit_model_id,
                             follow_result=follow)
