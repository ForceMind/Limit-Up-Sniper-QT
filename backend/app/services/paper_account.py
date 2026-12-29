'模拟盘账户 — 持仓 + 买卖记录 + A股T+1 + 盯市'
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


_DOC_NS = "paper_account"


def _doc_backend() -> str:
    from app.services.doc_store import backend
    return backend()


COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_DUTY = 0.0005
TRANSFER_FEE = 0.00001
# 预估冲击成本(单边bp): 买卖价差+滑点的估算。回测隐含12.4bp/边(买15bp/卖20bp
# 减去显性费率), 这里对齐。设 0 即退回"只算显性费率"的旧口径。
IMPACT_COST_RATE = float(os.getenv("PAPER_IMPACT_COST_BP", "12.4")) / 1e4


_LOAD_RETRIES = 5
_SAVE_RETRIES = 5
_RETRY_BASE_SLEEP = 0.01

_CODE_RE = re.compile(r"^[0-9]{6}(\.(SZ|SH|BJ))?$")

# 用户手动模拟盘的账户id(区别于 model_<id> / user_<name>_<model>)。
# 它是买单准入的唯一豁免对象 —— 见 PaperAccount.__init__ 的说明。
MANUAL_ACCOUNT_ID = "account"

# 账户级锁: PaperAccount 每次请求 new 一个实例, threading.Lock 挂实例挡不住并发
# (不同实例不共享)。故按账户文件绝对路径挂模块级锁, 同一账户的 买/卖/结算/重置 串行化,
# 防"负数量印钱 / 双花 / 丢单"(单进程内足够; 未来多 uvicorn worker 须换文件锁/DB事务)。
_ACCOUNT_LOCKS: dict[str, threading.Lock] = {}
_REGISTRY_LOCK = threading.Lock()


def _num(v, default: float = 0.0) -> float:
    """宽松取数(非数字/非有限数 → default)。账户里混进坏值时不该让读取路径炸掉。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _frozen_account_state(initial_cash: float, corrupt_marker: Path) -> dict[str, Any]:
    """账户文件真损坏时的冻结态(见 `PaperAccount._load` docstring)。"""
    return {"cash": 0.0, "initial_cash": initial_cash, "positions": {}, "trades": [],
            "_frozen": True,
            "_frozen_reason": f"账户文件损坏, 已备份至 {corrupt_marker.name}, "
                              "需人工核查后删除该备份方可恢复交易"}


def _safe_account_id(account_id: str) -> str:
    'account_id → 落盘用的安全形式(文件名/文档 key 都用它)'
    return "".join(c for c in account_id if c.isalnum() or c in "_-") or "account"


def account_exists(data_dir, account_id: str) -> bool:
    '该账户是否已有持久化状态'
    safe = _safe_account_id(account_id)
    if _doc_backend() == "sqlite":
        from app.services import doc_store
        return doc_store.sqlite_exists(data_dir, _DOC_NS, safe)
    return (Path(data_dir) / "paper" / f"{safe}.json").exists()


def _account_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _REGISTRY_LOCK:
        lk = _ACCOUNT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _ACCOUNT_LOCKS[key] = lk
        return lk


def fee_detail(side: str, amount: float) -> dict[str, float]:
    """费用构成明细 —— 让用户看得见真实交易摩擦, 而不是一个笼统的 fee 数字。"""
    commission = max(MIN_COMMISSION, amount * COMMISSION_RATE)
    stamp = amount * STAMP_DUTY if side == "SELL" else 0.0
    transfer = amount * TRANSFER_FEE
    impact = amount * IMPACT_COST_RATE
    return {
        "commission": round(commission, 2),
        "stamp": round(stamp, 2),
        "transfer": round(transfer, 2),
        "impact": round(impact, 2),
        "total": round(commission + stamp + transfer + impact, 2),
    }


def _fees(side: str, amount: float) -> float:
    return fee_detail(side, amount)["total"]


def min_commission_drag_bp(amount: float) -> float:
    """最低佣金给**本笔**带来的额外成本(bp) —— 即 `MIN_COMMISSION` 超出按比例佣金的部分。

    将额外佣金除以本笔成交金额，转换为基点。
    """
    try:
        a = float(amount)
    except (TypeError, ValueError):
        return float("inf")
    if not math.isfinite(a) or a <= 0:
        return float("inf")
    return max(0.0, MIN_COMMISSION - a * COMMISSION_RATE) / a * 1e4


def max_affordable_qty(cash: float, price: float, side: str = "BUY") -> int:
    '给定现金能买的最大整手数(**已扣手续费**)'
    if price <= 0 or cash <= 0:
        return 0
    probe = 100 * price                       # 以一手为样本取实际费率
    rate = fee_detail(side, probe)["total"] / probe if probe > 0 else 0.0
    lots = int(cash / (price * (1 + rate)) // 100) * 100
    # 非线性项(最低佣金)可能让估算偏大, 逐手回退到真正买得起为止
    while lots >= 100 and lots * price + fee_detail(side, lots * price)["total"] > cash:
        lots -= 100
    return max(0, lots)


def validate_order(code: str, price: float, qty: int, side: str) -> tuple[bool, str, str]:
    """服务层输入校验(与 API 层 Pydantic 双重把关): 防负数量/非有限价/注入代码。

    返回 (ok, 错误原因, 规整后的code)。买入强制100整数倍; 卖出允许零股/遗留持仓。
    """
    c = str(code).strip().upper()
    if not _CODE_RE.match(c):
        return False, "证券代码非法", c
    if not isinstance(price, (int, float)) or isinstance(price, bool) \
            or not math.isfinite(float(price)) or price <= 0:
        return False, "价格必须为正有限数", c
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        return False, "数量必须为正整数", c
    if side == "BUY" and qty % 100 != 0:
        return False, "买入数量必须为 100 的整数倍", c
    return True, "", c


def normalize_as_of(as_of: str | None, *, allow_history: bool = False) -> tuple[bool, str]:
    'as_of 规整(唯一校验点, buy/sell 都经过这里): 空/None → 今天(既有默认行为不变);'
    if not as_of:
        return True, date.today().isoformat()
    try:
        parsed = date.fromisoformat(as_of)
    except (ValueError, TypeError):
        return False, ""
    today = date.today()


    if parsed > today:
        return False, ""
    if parsed < today and not allow_history:
        return False, ""
    return True, as_of


def _migrate_unsettled_lots(pos: dict) -> None:

    if "unsettled_lots" in pos:
        return
    unsettled_qty = max(0, int(pos.get("qty", 0) or 0) - int(pos.get("available_qty", 0) or 0))
    old_entry = pos.get("entry_date", "")
    pos["unsettled_lots"] = (
        [{"qty": unsettled_qty, "entry_date": old_entry}] if unsettled_qty > 0 and old_entry else []
    )


class PaperAccount:
    def __init__(self, data_dir, initial_cash: float = 1_000_000.0,
                 account_id: str = "account", admission=None) -> None:
        'account_id: 多账户支持'
        safe = _safe_account_id(account_id)
        self.account_id = safe
        self.data_dir = Path(data_dir)   # T+1 结算要查交易日历(见 _settle_t1_locked)
        self.path = self.data_dir / "paper" / f"{safe}.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initial_cash = initial_cash
        self._lock = _account_lock(self.path)
        self.state = self._load(initial_cash)
        if admission is None and safe == MANUAL_ACCOUNT_ID:
            admission = False
        if admission is None:
            from app.services import universe


            cap = float(self.state.get("initial_cash") or initial_cash)
            admission = universe.admission(data_dir, capital=cap)
        self._admission = admission

    @contextmanager
    def _txn(self):
        '事务边界: 持账户锁 → 锁内重新读盘(防拿锁外旧state覆盖并发写) → 交给调用方'
        with self._lock:
            self.state = self._load(self._initial_cash)
            yield

    def _load(self, initial_cash: float) -> dict[str, Any]:
        '读账户'
        if _doc_backend() == "sqlite":


            from app.services import doc_store
            payload, rev = doc_store.sqlite_load(self.data_dir, _DOC_NS, self.account_id)
            self._doc_rev = rev
            if payload is None:
                return {"cash": initial_cash, "initial_cash": initial_cash,
                        "positions": {}, "trades": []}
            return payload
        corrupt_marker = self.path.with_suffix(".json.corrupt")
        if corrupt_marker.exists():
            return _frozen_account_state(initial_cash, corrupt_marker)
        if not self.path.exists():
            return {"cash": initial_cash, "initial_cash": initial_cash,
                    "positions": {}, "trades": []}
        last_io_err: Exception | None = None
        for attempt in range(_LOAD_RETRIES):
            try:
                raw = self.path.read_text(encoding="utf-8")
            except OSError as e:      # 并发 replace / 杀毒占用 / 瞬时权限 → 重试
                last_io_err = e
                time.sleep(_RETRY_BASE_SLEEP * (attempt + 1))
                continue
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError) as e:

                logger.warning("账户文件损坏, 已备份.corrupt(账户冻结, 拒绝交易直到人工核查): %s (%s)",
                               self.path, str(e)[:80])
                try:
                    self.path.replace(corrupt_marker)
                except OSError:
                    pass
                return _frozen_account_state(initial_cash, corrupt_marker)
        # 重试耗尽: fail-closed。宁可这笔交易失败, 也不能拿初始现金当真实余额。
        raise OSError(
            f"账户文件读取失败(已重试{_LOAD_RETRIES}次), 拒绝回退初始现金以防双花: "
            f"{self.path}") from last_io_err

    def _shadow(self, rec: dict) -> None:
        """控制面SQLite影子写(方案B第1步: 文件仍是真源, 异常绝不阻断交易)。"""
        try:
            from app.services.control_store import shadow_trade
            shadow_trade(self.path.parent.parent, self.account_id, rec)
        except Exception:
            pass

    # -- 权益高水位(风控回撤基线) ------------------------------------------
    def _peak_seed(self, total: float) -> float:
        """当前应当采用的高水位。**存量账户的迁移初值就定在这里**(见 observe_equity)。"""
        stored = _num(self.state.get("peak_asset"))
        if stored > 0:
            return max(stored, total)
        init = _num(self.state.get("initial_cash")) or _num(self._initial_cash)
        return max(init, total)

    def observe_equity(self, total_asset: float) -> float:
        '记录一次盯市权益观测, 返回账户的**权益高水位**(high-water mark)'
        t = _num(total_asset)
        if t <= 0:      # 缺价/异常观测不可信 —— 不动高水位(也不拿它当新低点)
            return self._peak_seed(0.0)
        with self._txn():
            peak = round(self._peak_seed(t), 2)
            if peak > _num(self.state.get("peak_asset")):
                self.state["peak_asset"] = peak
                self._save()
            return _num(self.state.get("peak_asset")) or peak

    def _assert_state_sane(self) -> None:
        '落盘前的载荷校验'
        pk = self.state.get("peak_asset")
        if pk is None:
            return
        try:
            v = float(pk)
        except (TypeError, ValueError) as e:
            raise ValueError(f"账户 peak_asset 必须是数字, 收到 {pk!r}") from e
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"账户 peak_asset 必须是 > 0 的有限数, 收到 {pk!r}")

    def _save(self) -> None:
        self._assert_state_sane()
        if _doc_backend() == "sqlite":
            # rev 乐观锁 = 跨进程版的"读-改-写持锁": 冲突不覆盖, 抛异常让这笔
            # 交易失败(调用方在 _txn 内, 异常不落盘)。
            from app.services import doc_store
            self._doc_rev = doc_store.sqlite_save(
                self.data_dir, _DOC_NS, self.account_id,
                self.state, getattr(self, "_doc_rev", 0))
            self._shadow_state()
            return


        tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")


        last_err: Exception | None = None
        for attempt in range(_SAVE_RETRIES):
            try:
                tmp.replace(self.path)
                self._shadow_state()
                return
            except OSError as e:
                last_err = e
                time.sleep(_RETRY_BASE_SLEEP * (attempt + 1))
        tmp.unlink(missing_ok=True)
        raise OSError(f"账户落盘失败(已重试{_SAVE_RETRIES}次): {self.path}") from last_err

    def _shadow_state(self) -> None:
        '现金+持仓影子双写'
        try:
            from app.services.control_store import shadow_account_state
            shadow_account_state(self.path.parent.parent, self.path.stem, self.state)
        except Exception:
            pass

    # -- 交易 --------------------------------------------------------------
    def buy(self, code: str, price: float, qty: int, name: str = "", as_of: str | None = None,
            source_action_id: str = "", meta: dict | None = None, at_time: str = "",
            allow_history: bool = False) -> dict:
        'source_action_id: 跟随投递的来源动作ID'


        ok, err, code = validate_order(code, price, qty, "BUY")
        if not ok:
            return {"status": "rejected", "reason": err, "terminal": True}
        ok_date, d = normalize_as_of(as_of, allow_history=allow_history)
        if not ok_date:
            return {"status": "rejected",
                    "reason": "as_of 非法(需 ISO 日期; 未来日期一律拒绝; 历史日期仅限回放路径)",
                    "terminal": True}
        # 统一可交易范围准入(唯一强制点; 卖出不设限 —— 范围收窄后仍须能清掉存量持仓)
        if self._admission:
            allowed, why = self._admission(code)
            if not allowed:
                return {"status": "rejected", "reason": why or "超出可交易范围",
                        "terminal": True}
        with self._txn():   # 锁 + 锁内重读, 校现金与写入同一事务(防并发双花)
            if self.state.get("_frozen"):   # 见 _load: 损坏后冻结, 拒绝且 terminal
                return {"status": "rejected", "reason": self.state.get(
                    "_frozen_reason", "账户已冻结, 需人工核查"), "terminal": True}
            if source_action_id and any(
                    t.get("source_action_id") == source_action_id
                    for t in self.state.get("trades", [])):
                return {"status": "duplicate", "reason": "该动作已投递过"}
            amount = price * qty
            fees = fee_detail("BUY", amount)
            fee = fees["total"]
            cost = amount + fee
            if cost > self.state["cash"]:
                return {"status": "rejected", "reason": "现金不足", "need": cost,
                        "cash": self.state["cash"]}
            self.state["cash"] -= cost
            pos = self.state["positions"].get(code) or {
                "code": code, "name": name, "qty": 0, "available_qty": 0,
                "cost_amount": 0.0, "entry_date": d, "unsettled_lots": [],
            }
            _migrate_unsettled_lots(pos)   # 老数据(无此字段)懒迁移, 见该函数说明
            pos["qty"] += qty
            pos["cost_amount"] += cost
            pos["name"] = name or pos.get("name", "")


            pos["unsettled_lots"].append({"qty": qty, "entry_date": d})


            pending = sorted(lot["entry_date"] for lot in pos["unsettled_lots"])
            pos["entry_date"] = pending[0] if pending else d
            self.state["positions"][code] = pos
            rec = {"date": d, "side": "BUY", "code": code, "name": name,
                   "price": price, "qty": qty, "amount": round(amount, 2), "fee": fee,
                   "fee_detail": fees}   # 费用构成(含预估冲击成本), 前端可展开
            if at_time:
                rec["time"] = at_time   # 成交时刻(前端显示买卖时间点 + 分时图标注)
            if source_action_id:
                rec["source_action_id"] = source_action_id
            if meta:
                rec.update(meta)
            self.state["trades"].append(rec)
            self._save()
            self._shadow(rec)
            return {"status": "ok", "trade": rec, "cash": round(self.state["cash"], 2)}

    def sell(self, code: str, price: float, qty: int, as_of: str | None = None,
             source_action_id: str = "", meta: dict | None = None, at_time: str = "",
             allow_history: bool = False) -> dict:
        ok, err, code = validate_order(code, price, qty, "SELL")
        if not ok:
            return {"status": "rejected", "reason": err, "terminal": True}
        ok_date, d = normalize_as_of(as_of, allow_history=allow_history)
        if not ok_date:
            return {"status": "rejected",
                    "reason": "as_of 非法(需 ISO 日期; 未来日期一律拒绝; 历史日期仅限回放路径)",
                    "terminal": True}
        with self._txn():
            if self.state.get("_frozen"):   # 见 buy(): 不加这条会被"可用数量不足"
                return {"status": "rejected", "reason": self.state.get(  # 误导成T+1
                    "_frozen_reason", "账户已冻结, 需人工核查"), "terminal": True}
            if source_action_id and any(
                    t.get("source_action_id") == source_action_id
                    for t in self.state.get("trades", [])):
                return {"status": "duplicate", "reason": "该动作已投递过"}
            pos = self.state["positions"].get(code)
            if not pos or pos["available_qty"] < qty:
                return {"status": "rejected", "reason": "可用数量不足(T+1?)",
                        "available": (pos or {}).get("available_qty", 0)}
            amount = price * qty
            fees = fee_detail("SELL", amount)
            fee = fees["total"]
            self.state["cash"] += amount - fee
            avg = pos["cost_amount"] / pos["qty"] if pos["qty"] else 0
            pos["cost_amount"] -= avg * qty
            pos["qty"] -= qty
            pos["available_qty"] -= qty
            if pos["qty"] <= 0:
                self.state["positions"].pop(code, None)
            rec = {"date": d, "side": "SELL", "code": code, "name": pos.get("name", ""),
                   "price": price, "qty": qty, "amount": round(amount, 2), "fee": fee,
                   "fee_detail": fees,   # 费用构成(含预估冲击成本), 前端可展开
                   # 本笔已实现盈亏(净额-成本): 前端交割单/收益曲线的数据源
                   "realized_pnl": round(amount - fee - avg * qty, 2)}
            if at_time:
                rec["time"] = at_time
            if source_action_id:
                rec["source_action_id"] = source_action_id
            if meta:
                rec.update(meta)
            self.state["trades"].append(rec)
            self._save()
            self._shadow(rec)
            return {"status": "ok", "trade": rec, "cash": round(self.state["cash"], 2)}

    def mark_available(self, code: str) -> None:
        """把某持仓立即置为可卖(跟随接管组合语义: 复制的是模型早已持有的仓, 非当日新建)。"""
        with self._txn():
            pos = self.state["positions"].get(code)
            if pos:
                pos["available_qty"] = pos["qty"]
                pos["entry_date"] = ""   # 标记为接管仓(非当日买入), settle_t1 不会回退


                pos["unsettled_lots"] = []
                self._save()

    def _purge_shadow(self) -> None:
        '账户被清空/销毁时同步清掉影子成交(异常绝不阻断)'
        try:
            from app.services.control_store import purge_account
            purge_account(self.path.parent.parent, self.account_id)
        except Exception:
            pass

    def _purge_derived_artifacts(self) -> None:

        p = self.path.parent.parent / "equity" / f"{self.account_id}.jsonl"
        try:
            p.unlink(missing_ok=True)
        except Exception as e:
            logger.warning("账户派生产物清理失败(account=%s, file=%s): %s —— "
                           "旧世代权益曲线仍在, 回撤可能跨世代失真",
                           self.account_id, p.name, str(e)[:80])

    def _replace_shadow_snapshot(self) -> None:
        """把影子库里本账户的**全部行**一次性换成当前 state(单事务)。异常绝不阻断。"""
        try:
            from app.services.control_store import replace_account_snapshot
            replace_account_snapshot(self.path.parent.parent, self.account_id, self.state)
        except Exception:
            pass

    def reset(self) -> dict:
        '重置账户回初始资金(清空持仓/交易)'
        with self._txn():
            self.state = {"cash": self._initial_cash, "initial_cash": self._initial_cash,
                          "positions": {}, "trades": []}
            self._save()
            self._replace_shadow_snapshot()
            self._purge_derived_artifacts()   # 锁内: 与文件变更同一把锁, 理由同上
        return {"status": "ok", "cash": self._initial_cash}

    def _wipe_files_locked(self) -> None:
        '在持有 `self._lock` 前提下: 删账本(**当前后端的那一份**) + 清影子 +'
        try:
            self.path.unlink(missing_ok=True)
        except Exception:
            pass
        if _doc_backend() == "sqlite":
            from app.services import doc_store
            doc_store.sqlite_delete(self.data_dir, _DOC_NS, self.account_id)
            self._doc_rev = 0     # 行没了, 下次 _save 必须走 INSERT 分支而不是拿旧 rev
        self._purge_shadow()
        self._purge_derived_artifacts()

    def purge(self) -> None:

        with self._lock:
            self._wipe_files_locked()

    def destroy(self) -> None:
        '删除该账户的持久化文件并清掉锁注册'
        with self._lock:
            self._wipe_files_locked()
        with _REGISTRY_LOCK:
            _ACCOUNT_LOCKS.pop(str(self.path.resolve()), None)

    def settle_t1(self) -> None:
        '次日结算: 昨日买入的持仓转为可用(T+1)'
        with self._txn():
            if self._settle_t1_locked():
                self._save()

    def _settle_t1_locked(self) -> bool:
        '返回是否真的改动了持仓(供调用方决定要不要落盘)'
        from app.services.trade_calendar import trading_days_between
        today = date.today()
        changed = False
        for pos in self.state["positions"].values():
            _migrate_unsettled_lots(pos)
            lots = pos.get("unsettled_lots") or []
            if not lots:
                continue
            matured_qty, remaining = 0, []
            for lot in lots:
                try:
                    # 闭区间计数, 建仓当天算1天, -1 才是"已经过去的完整交易日数"
                    held = trading_days_between(lot["entry_date"], today,
                                                data_dir=self.data_dir) - 1
                except (ValueError, TypeError, KeyError):
                    # 建仓日解析失败(脏数据): 不永久锁死用户资产, 按已解冻处理并报警,
                    # 留痕供人工核查 —— 与 _load() 的"临时IO失败绝不回退初始现金"同一
                    # 原则的另一面: 这里宁可少保护一天, 不可让脏数据把仓位锁死。
                    logger.warning("持仓 %s 的 unsettled lot 建仓日非法, 按已解冻处理: %r",
                                  pos.get("code"), lot)
                    held = 1
                if held >= 1:
                    matured_qty += int(lot.get("qty", 0) or 0)
                else:
                    remaining.append(lot)
            if matured_qty > 0 or len(remaining) != len(lots):
                pos["available_qty"] = int(pos.get("available_qty", 0) or 0) + matured_qty
                pos["unsettled_lots"] = remaining
                changed = True
        return changed

    def snapshot(self, last_prices: dict[str, float]) -> dict:
        '给前端的账户快照: 现金/持仓盈亏/总资产'
        positions = []
        market_value = 0.0
        for code, pos in self.state["positions"].items():
            real_lp = last_prices.get(code)
            priced = bool(real_lp)
            lp = real_lp or (pos["cost_amount"] / pos["qty"] if pos["qty"] else 0)
            mv = lp * pos["qty"]
            market_value += mv
            avg = pos["cost_amount"] / pos["qty"] if pos["qty"] else 0
            positions.append({
                "code": code, "name": pos.get("name", ""),
                "qty": pos["qty"], "available_qty": pos["available_qty"],
                "cost_price": round(avg, 3), "last_price": round(lp, 3),
                "market_value": round(mv, 2),
                "pnl": round(mv - pos["cost_amount"], 2),
                "pnl_pct": round((lp / avg - 1) * 100, 2) if avg else 0.0,
                # 估值来源: 前端用它区分"真的持平"与"没取到价"
                "price_source": "realtime" if priced else "cost_fallback",
                "priced": priced,
            })
        total = self.state["cash"] + market_value


        from app.services.trade_reversal import exclude_reversed
        _trades_for_display = exclude_reversed(self.state["trades"])
        return {
            "cash": round(self.state["cash"], 2),
            "market_value": round(market_value, 2),
            "total_asset": round(total, 2),
            "total_pnl": round(total - self.state["initial_cash"], 2),
            "total_pnl_pct": round((total / self.state["initial_cash"] - 1) * 100, 2),
            "positions": positions,
            "recent_trades": _trades_for_display[-20:][::-1],
        }
