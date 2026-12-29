'将模型的动作按比例应用到跟随者的模拟账户'
from __future__ import annotations

import json
import logging
from datetime import date

from app.services.paper_account import PaperAccount, max_affordable_qty

logger = logging.getLogger(__name__)


def total_asset(acc: PaperAccount, prices: dict[str, float]) -> float:
    """账户总资产 = 现金 + Σ持仓市值(现价缺失回退成本均价)。"""
    total = float(acc.state.get("cash", 0) or 0)
    for code, pos in (acc.state.get("positions") or {}).items():
        qty = int(pos.get("qty", 0) or 0)
        if qty <= 0:
            continue
        px = float(prices.get(code) or 0)
        if px <= 0:
            px = float(pos.get("cost_amount", 0) or 0) / qty
        total += px * qty
    return total


def _affordable_lots(cash: float, price: float) -> int:
    '现金能买的整手股数'
    return max_affordable_qty(cash, price, "BUY")


def seed_follow_account(data_dir, model, acc: PaperAccount,
                        last_prices: dict[str, float],
                        macc: PaperAccount | None = None) -> int:
    '按比例接管模型当前组合: 模型每个持仓占模型总资产 w% → 用户按 w%×初始资金'
    if macc is None:
        macc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                            account_id=f"model_{model.id}")
    mtotal = total_asset(macc, last_prices)
    if mtotal <= 0:
        return 0
    user_cash0 = float(acc.state.get("initial_cash", 0) or 0)
    d = date.today().isoformat()
    n = 0
    for code, pos in (macc.state.get("positions") or {}).items():
        mqty = int(pos.get("qty", 0) or 0)
        if mqty < 100:
            continue
        px = float(last_prices.get(code) or 0)
        if px <= 0:
            px = float(pos.get("cost_amount", 0) or 0) / mqty   # 回退模型成本均价(含费)
        if px <= 0:
            continue
        w = (px * mqty) / mtotal                      # 该持仓占模型总资产比例
        qty = int(w * user_cash0 / px / 100) * 100    # 用户按同比例金额换算整手
        qty = min(qty, _affordable_lots(float(acc.state.get("cash", 0)), px))
        if qty < 100:
            continue
        # reason 落进成交记录(meta 会 rec.update 进账本): 建仓回放的成交在用户端
        # 成交记录照常记入当前交易日，并明确区分初次同步和模型当日买入。
        r = acc.buy(code, px, qty, name=str(pos.get("name", "")), as_of=d,
                    meta={"seed_sync": True,
                          "reason": "开始跟随·同步模型当前持仓(接管持仓, 非模型当日买入)"})
        if r.get("status") == "ok":
            acc.mark_available(code)                  # 接管语义: 立即可卖
            n += 1
    return n


def _already_delivered(uacc: PaperAccount, action_id: str) -> bool:
    '该动作是否已经在账本里成交过(source_action_id 幂等键)'
    return bool(action_id) and any(
        t.get("source_action_id") == action_id for t in uacc.state.get("trades", []))


def _sync_buy(uacc: PaperAccount, action: dict, model_total: float,
              prices: dict[str, float], as_of: str) -> str:
    """模型买入 → 用户按'金额占模型总资产比例'换算到自己总资产, 同价整手买入。

    返回投递状态: delivered / duplicate / skipped:*(终态) / failed:*(可重试)。"""
    price = float(action.get("price") or 0)
    mqty = int(action.get("qty") or 0)
    if price <= 0 or mqty <= 0 or model_total <= 0:
        return "skipped:bad_action"
    if _already_delivered(uacc, str(action.get("action_id") or "")):
        return "duplicate"
    # 现金不足一手 = 暂时性(等卖出回款/重试), **必须先于比例判定**——否则现金被掏空时
    # utotal→0 会误判成 skipped 终态, 后续 SELL 又成 no_position 终态 = 永久偏离(评审P1-3场景)
    afford = _affordable_lots(float(uacc.state.get("cash", 0)), price)
    if afford < 100:
        return "failed:cash"


    bw = action.get("buy_weight")
    w = float(bw) if bw is not None else (price * mqty) / model_total
    utotal = total_asset(uacc, prices)
    qty = int(w * utotal / price / 100) * 100
    if qty < 100:
        return "skipped:low_lot"      # 现金够但按比例应买不足一手: 终态(重试也不会变)
    qty = min(qty, afford)
    # allow_history: 跟随投递重放模型历史动作(受信路径, as_of=动作原始日期,
    # 用户晚几天开跟随时补投旧动作是常态)
    r = uacc.buy(action["code"], price, qty, name=str(action.get("name", "")),
                 as_of=as_of, source_action_id=str(action.get("action_id", "")),
                 at_time=str(action.get("time", "")),   # 传递买入时刻给跟随账户
                 allow_history=True)
    if r.get("status") == "ok":
        return "delivered"
    if r.get("status") == "duplicate":
        return "duplicate"
    if r.get("terminal"):


        return f"skipped:{r.get('reason', 'rejected')}"
    return f"failed:{r.get('reason', 'rejected')}"   # 现金不足等: 暂时性, 可重试


def _sync_sell(uacc: PaperAccount, action: dict, macc: PaperAccount, as_of: str) -> str:
    """模型卖出该持仓的 s% → 用户卖出自己该持仓的 s%(清仓=全卖, 含零股)。"""
    code = str(action.get("code") or "")
    price = float(action.get("price") or 0)
    mqty = int(action.get("qty") or 0)
    upos = (uacc.state.get("positions") or {}).get(code)
    if price <= 0 or mqty <= 0:
        return "skipped:bad_action"
    if _already_delivered(uacc, str(action.get("action_id") or "")):
        return "duplicate"
    if not upos:
        return "skipped:no_position"  # 用户本就无此仓(如当初建仓不足一手): 终态
    # 模型卖出比例: 优先用动作生成时快照的 sell_ratio(评审 #6: 多笔积压时,
    # 从模型"最终"账户反推会把首笔误判成清仓 — 400+600全卖会把首笔400算成100%)。
    ratio = action.get("sell_ratio")
    if ratio is not None:
        s = float(ratio)
    else:
        # 兼容旧 outbox(无快照): 回退到从最终态反推(单笔准确, 多笔积压时不准)
        mpos_after = (macc.state.get("positions") or {}).get(code)
        qty_before = int((mpos_after or {}).get("qty", 0) or 0) + mqty
        s = mqty / qty_before if qty_before > 0 else 1.0
    avail = int(upos.get("available_qty", 0) or 0)
    if avail <= 0:
        return "failed:t1_locked"     # T+1 锁定: 可重试(次日 settle 后可卖)
    if s >= 0.999:
        sell_qty = avail              # 模型清仓 → 用户全卖(含零股)
    else:
        sell_qty = min(avail, int(int(upos.get("qty", 0)) * s / 100) * 100)
    if sell_qty <= 0:
        return "skipped:low_lot"
    # allow_history: 跟随同步重放模型历史动作(受信路径, as_of=动作原始日期)
    r = uacc.sell(code, price, sell_qty, as_of=as_of, allow_history=True,
                  source_action_id=str(action.get("action_id", "")),
                  at_time=str(action.get("time", "")))   # 传递卖出时刻给跟随账户
    if r.get("status") == "ok":
        return "delivered"
    if r.get("status") == "duplicate":
        return "duplicate"
    return f"failed:{r.get('reason', 'rejected')}"


_SYNC_DONE_CAP = 200   # follows.json 每用户已投递终态记录上限(防无界膨胀)


def _read_outbox(data_dir, model_id: str) -> list[tuple[int, dict]]:
    '全量读 outbox, 返回 (seq, action)'
    try:
        from app.services.control_store import read_outbox as _db_outbox
        db = _db_outbox(data_dir, model_id)
        if db is not None:
            return db
    except Exception:
        pass
    from app.services.model_runner import _actions_path
    p = _actions_path(data_dir, model_id)
    if not p.exists():
        return []
    out: list[tuple[int, dict]] = []
    for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append((i, json.loads(ln)))
        except Exception:
            continue
    return out


def outbox_size(data_dir, model_id: str) -> int:
    """outbox 当前行数(跟随建立时记为 start_seq: 只投递之后的动作)。"""
    from app.services.model_runner import _actions_path
    p = _actions_path(data_dir, model_id)
    if not p.exists():
        return 0
    return sum(1 for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip())


def rebuild_outbox(data_dir, model) -> int:
    '崩溃自愈(评审四轮P1-2): 模型账本先带 source_action_id 成交、后写 outbox ——'
    from app.services.model_runner import record_action
    macc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                        account_id=f"model_{model.id}")
    existing = {str(a.get("action_id") or "") for _, a in _read_outbox(data_dir, model.id)}
    n = 0
    for t in macc.state.get("trades", []):
        aid = str(t.get("source_action_id") or "")
        if not aid or aid in existing:
            continue
        rebuilt = {
            "date": t.get("date", ""), "side": t.get("side", ""),
            "code": t.get("code", ""), "name": t.get("name", ""),
            "price": t.get("price", 0), "qty": t.get("qty", 0),
            "reason": "补录(崩溃恢复)", "action_id": aid,
        }


        for k in ("sell_ratio", "model_qty_before", "buy_weight"):
            if k in t:
                rebuilt[k] = t[k]
        record_action(data_dir, model.id, rebuilt)
        existing.add(aid)
        n += 1
    if n:
        logger.warning("outbox 自愈: 模型 %s 从账本补建 %d 条丢失动作", model.id, n)
    return n


def deliver_pending_actions(data_dir, model, last_prices: dict[str, float],
                            as_of: str | None = None) -> dict:
    '把模型 outbox 未投递动作按比例联动到所有跟随者(幂等+账本序游标+顺序消费+可重试)'
    from app.services.model_runner import (
        _FOLLOW_LOCK,
        load_follows,
        load_follows_for_update,
        save_follows,
    )

    rebuild_outbox(data_dir, model)
    outbox = _read_outbox(data_dir, model.id)
    follows = load_follows(data_dir)
    targets = {u: info for u, info in follows.items()
               if info.get("model_id") == model.id}
    totals = {"followers": len(targets), "delivered": 0, "duplicate": 0,
              "skipped": 0, "failed": 0}
    if not targets or not outbox:
        return totals
    d = as_of or date.today().isoformat()
    macc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                        account_id=f"model_{model.id}")
    mtotal = total_asset(macc, last_prices)


    ledger_idx = {str(t.get("source_action_id") or ""): i
                  for i, t in enumerate(macc.state.get("trades", []))
                  if t.get("source_action_id")}
    ordered = sorted(
        (a for _seq, a in outbox
         if str(a.get("action_id") or "") in ledger_idx),
        key=lambda a: ledger_idx[str(a.get("action_id"))])
    sync_updates: dict[str, dict] = {}
    consumed_updates: dict[str, int] = {}   # 单调消费游标(评审R3 #7)
    for username, info in targets.items():
        if "start_ledger_idx" in info:
            start_idx = int(info.get("start_ledger_idx") or 0)
        else:
            # 旧跟随记录(行号游标时代): 无法映射到账本索引, 保守取当前账本长度
            # (不重放任何历史; 此后新动作正常投递)。重新跟随会写新游标。
            start_idx = len(macc.state.get("trades", []))
            info["start_ledger_idx"] = start_idx
        # 单调消费游标(评审R3 #7): floor = max(跟随起点, 已消费游标)。已终态消费的动作
        # 由游标挡住, 不再依赖会被淘汰的 done(200上限) → 消除"done淘汰后旧动作重放"。
        # done 退化为近窗口幂等审计。hw = 本轮结束时推进到的新消费游标。
        floor = max(start_idx, int(info.get("consumed_ledger_idx") or 0))
        hw = floor
        done: dict[str, str] = dict((info.get("sync") or {}).get("done") or {})
        counts = {"delivered": 0, "duplicate": 0, "skipped": 0, "failed": 0}
        try:
            uacc = PaperAccount(data_dir, initial_cash=model.initial_capital,
                                account_id=info.get("account_id", f"user_{username}_{model.id}"))
            uacc.settle_t1()
            for a in ordered:
                aid = str(a.get("action_id") or "")
                idx = ledger_idx[aid]
                if idx < floor:
                    continue   # 跟随前/已消费(游标下方): seed 已接管或已投递, 不重放
                if aid in done:
                    hw = max(hw, idx + 1)   # 已终态: 推进游标, 之后可从 done 淘汰而不重放
                    continue
                if a.get("side") == "BUY":
                    status = _sync_buy(uacc, a, mtotal, last_prices, d)
                else:
                    status = _sync_sell(uacc, a, macc, d)
                key = status.split(":", 1)[0]
                counts[key if key in counts else "failed"] += 1
                if key == "failed":
                    logger.info("跟随投递待重试(user=%s action=%s): %s —— 本轮停止后续动作(保序)",
                                username, aid[:8], status)
                    break      # 顺序消费: 首个可重试失败即停(不推进游标越过它), 下轮重试
                done[aid] = status
                hw = max(hw, idx + 1)   # 终态: 推进单调消费游标
        except Exception as e:
            counts["failed"] += 1
            logger.warning("跟随投递异常(user=%s model=%s): %s", username, model.id, e)
        consumed_updates[username] = hw       # 本轮推进后的消费游标
        if len(done) > _SYNC_DONE_CAP:        # 只留最新 N 条终态(游标下方的可安全淘汰)
            done = dict(list(done.items())[-_SYNC_DONE_CAP:])
        sync_updates[username] = {
            "done": done,
            "last_at": d,
            "last_result": counts,
            "status": "degraded" if counts["failed"] else "healthy",
        }
        for k in ("delivered", "duplicate", "skipped", "failed"):
            totals[k] += counts[k]
    # 投递状态原子落盘(审计/对账: 前端可见 healthy/degraded)
    with _FOLLOW_LOCK:
        latest, _rev = load_follows_for_update(data_dir)
        for username, sync in sync_updates.items():
            if username in latest and latest[username].get("model_id") == model.id:
                latest[username]["sync"] = sync
                # 旧行号游标记录迁移到账本游标(上面保守取当前账本长度)
                if "start_ledger_idx" not in latest[username] and username in targets:
                    latest[username]["start_ledger_idx"] = targets[username].get("start_ledger_idx", 0)
                # 单调消费游标(评审R3 #7): 持久化推进后的游标, 下轮不再重放已消费动作
                if username in consumed_updates:
                    latest[username]["consumed_ledger_idx"] = consumed_updates[username]
        # ⚠️ 必须走 save_follows(原子写 + 影子双写)。这里曾只 atomic_write_text,
        # 于是 consumed_ledger_idx 每投递一轮就与影子库拉开一格 → 一致性巡检永远
        # 不匹配、切读永远开不了; 万一切读开了还会重放已投递动作。详见 save_follows。
        save_follows(data_dir, latest, _rev)
    return totals
