"""跟随引擎: 按比例接管(seed) + outbox幂等投递/重试 + 发布顺序(评审三轮P1根治)。"""
from __future__ import annotations

import json

from app.services.follow_engine import deliver_pending_actions, total_asset
from app.services.model_runner import follow_model, load_follows, record_action
from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel


def _model(mid="m30k", cap=30000.0, listed=True) -> QuantModel:
    return QuantModel(id=mid, name=f"测试{mid}", source="evolution",
                      genome=Genome(strategy_id="s"), initial_capital=cap, listed=listed)


def _seed_model_account(tmp_path, model, positions: dict[str, tuple[float, int]]):
    """给模型账户造持仓: {code: (买价, qty)}。历史日买入(T+1早已可用)。"""
    acc = PaperAccount(tmp_path, initial_cash=model.initial_capital,
                       account_id=f"model_{model.id}")
    for code, (px, qty) in positions.items():
        r = acc.buy(code, px, qty, name=f"股票{code}", as_of="2000-01-01", allow_history=True)
        assert r["status"] == "ok", r
    acc.settle_t1()
    return acc


def _model_trade(tmp_path, model, macc, side, code, price, qty,
                 name="", as_of="2000-01-02", record=True):
    """模拟真实模型交易路径: 账本带 source_action_id 成交 + (可选)写 outbox。
    record=False 模拟"账本落盘后、outbox写入前崩溃"。返回 action_id。"""
    from uuid import uuid4
    aid = uuid4().hex
    if side == "BUY":
        r = macc.buy(code, price, qty, name=name, as_of=as_of, source_action_id=aid,
                     allow_history=True)
    else:
        r = macc.sell(code, price, qty, as_of=as_of, source_action_id=aid,
                      allow_history=True)
    assert r["status"] == "ok", r
    if record:
        record_action(tmp_path, model.id, {"date": as_of, "side": side, "code": code,
                                           "name": name, "price": price, "qty": qty,
                                           "action_id": aid})
    return aid


def test_seed_is_proportional_and_immediately_sellable(tmp_path):
    m = _model()
    _seed_model_account(tmp_path, m, {"600001": (10.0, 1000)})
    r = follow_model(str(tmp_path), "alice", m, last_prices={"600001": 12.0})
    assert r["status"] == "ok" and r["seeded_positions"] == 1
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    assert uacc.state["initial_cash"] == 30000.0
    pos = uacc.state["positions"]["600001"]

    assert 800 <= pos["qty"] <= 1000
    avg = pos["cost_amount"] / pos["qty"]
    assert 12.0 <= avg < 12.1
    assert pos["available_qty"] == pos["qty"]


def test_seed_proportion_caps_at_cash(tmp_path):
    m = _model(mid="mtight", cap=30000.0)
    _seed_model_account(tmp_path, m, {"600002": (10.0, 1000)})

    r = follow_model(str(tmp_path), "bob", m, last_prices={"600002": 100.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    pos = uacc.state["positions"]["600002"]
    assert pos["qty"] == 200
    assert uacc.state["cash"] > 0


def test_model_full_exit_syncs_full_exit_even_scaled_down(tmp_path):
    """P1-2 完整生命周期: 缩量建仓(200 vs 模型1000)后, 模型清仓 → 用户也清仓(非整单拒)。"""
    m = _model(mid="mexit", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {"600003": (10.0, 1000)})
    r = follow_model(str(tmp_path), "carol", m, last_prices={"600003": 100.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    assert uacc.state["positions"]["600003"]["qty"] == 200

    _model_trade(tmp_path, m, macc, "SELL", "600003", 100.0, 1000)
    res = deliver_pending_actions(tmp_path, m, {"600003": 100.0})
    assert res["delivered"] == 1 and res["failed"] == 0
    uacc2 = PaperAccount(tmp_path, account_id=r["account_id"])
    assert "600003" not in uacc2.state["positions"]


def test_partial_sell_syncs_proportionally(tmp_path):
    m = _model(mid="mpart", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {"600004": (10.0, 1000)})
    r = follow_model(str(tmp_path), "dave", m, last_prices={"600004": 12.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    uqty = uacc.state["positions"]["600004"]["qty"]
    _model_trade(tmp_path, m, macc, "SELL", "600004", 12.0, 400)
    deliver_pending_actions(tmp_path, m, {"600004": 12.0})
    uacc2 = PaperAccount(tmp_path, account_id=r["account_id"])
    left = uacc2.state["positions"]["600004"]["qty"]

    assert left == uqty - int(uqty * 0.4 / 100) * 100


def test_buy_syncs_proportionally(tmp_path):
    m = _model(mid="mbuy", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "eve", m, last_prices={})
    _model_trade(tmp_path, m, macc, "BUY", "600005", 10.0, 900, name="新仓")
    deliver_pending_actions(tmp_path, m, {"600005": 10.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    pos = uacc.state["positions"].get("600005")
    assert pos and pos["qty"] == 900
    assert pos["available_qty"] == 0


def test_delivery_is_idempotent(tmp_path):
    """P1(三轮): 同一动作重复投递不会重复成交(状态游标+账本source_action_id双保险)。"""
    m = _model(mid="midem", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "judy", m, last_prices={})
    _model_trade(tmp_path, m, macc, "BUY", "600011", 10.0, 900)
    deliver_pending_actions(tmp_path, m, {"600011": 10.0})
    q1 = PaperAccount(tmp_path, account_id=r["account_id"]).state["positions"]["600011"]["qty"]

    res2 = deliver_pending_actions(tmp_path, m, {"600011": 10.0})
    assert res2["delivered"] == 0

    follows = load_follows(tmp_path)
    follows["judy"].pop("sync", None)
    follows["judy"].pop("consumed_ledger_idx", None)
    (tmp_path / "follows.json").write_text(json.dumps(follows, ensure_ascii=False),
                                           encoding="utf-8")
    res3 = deliver_pending_actions(tmp_path, m, {"600011": 10.0})
    assert res3["duplicate"] == 1 and res3["delivered"] == 0
    q2 = PaperAccount(tmp_path, account_id=r["account_id"]).state["positions"]["600011"]["qty"]
    assert q2 == q1


def test_failed_delivery_retries_until_success(tmp_path):
    'P1(三轮): 投递失败(T+1锁定)不落终态 → 下次调用自动重试成功(不再永久漏单)'
    from datetime import date as _date
    m = _model(mid="mretry", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {"600012": (10.0, 1000)})
    r = follow_model(str(tmp_path), "kate", m, last_prices={"600012": 10.0})
    acc_path = tmp_path / "paper" / f"{r['account_id']}.json"

    st = json.loads(acc_path.read_text(encoding="utf-8"))
    st["positions"]["600012"]["available_qty"] = 0
    st["positions"]["600012"]["entry_date"] = _date.today().isoformat()
    st["positions"]["600012"]["unsettled_lots"] = [
        {"qty": 1000, "entry_date": _date.today().isoformat()}]
    acc_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    _model_trade(tmp_path, m, macc, "SELL", "600012", 10.0, 1000, as_of="2000-01-03")
    res1 = deliver_pending_actions(tmp_path, m, {"600012": 10.0})
    assert res1["failed"] == 1 and res1["delivered"] == 0
    assert load_follows(tmp_path)["kate"]["sync"]["status"] == "degraded"

    st = json.loads(acc_path.read_text(encoding="utf-8"))
    st["positions"]["600012"]["entry_date"] = "2000-01-02"
    st["positions"]["600012"]["unsettled_lots"] = [{"qty": 1000, "entry_date": "2000-01-02"}]
    acc_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    res2 = deliver_pending_actions(tmp_path, m, {"600012": 10.0})
    assert res2["delivered"] == 1
    assert "600012" not in PaperAccount(tmp_path, account_id=r["account_id"]).state["positions"]
    assert load_follows(tmp_path)["kate"]["sync"]["status"] == "healthy"


def test_no_replay_of_prefollow_history(tmp_path):
    """四轮P1-1: 跟随前的历史BUY绝不重放——seed已按比例接管, 重放=双倍持仓。"""
    m = _model(mid="mhist", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})

    _model_trade(tmp_path, m, macc, "BUY", "600021", 10.0, 900)
    r = follow_model(str(tmp_path), "mia", m, last_prices={"600021": 10.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    seeded_qty = uacc.state["positions"]["600021"]["qty"]
    res = deliver_pending_actions(tmp_path, m, {"600021": 10.0})
    assert res["delivered"] == 0
    uacc2 = PaperAccount(tmp_path, account_id=r["account_id"])
    assert uacc2.state["positions"]["600021"]["qty"] == seeded_qty


def test_outbox_rebuilt_from_ledger_after_crash(tmp_path):
    """四轮P1-2: 模型账本已成交但outbox写入前崩溃 → 从账本自愈补建, 用户不漏单。"""
    m = _model(mid="mcrash", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "nina", m, last_prices={})

    aid = _model_trade(tmp_path, m, macc, "BUY", "600022", 10.0, 900,
                       name="崩溃单", record=False)
    assert not (tmp_path / "model_actions" / f"{m.id}.jsonl").exists()
    res = deliver_pending_actions(tmp_path, m, {"600022": 10.0})
    assert res["delivered"] == 1
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    assert uacc.state["positions"]["600022"]["qty"] == 900

    outbox = (tmp_path / "model_actions" / f"{m.id}.jsonl").read_text(encoding="utf-8")
    assert aid in outbox


def test_recovered_prefollow_action_not_replayed_for_new_follower(tmp_path):
    """五轮P1-1复现①: 崩溃丢失的**跟随前**动作被恢复后, 不得对新跟随者重放
    (seed已接管持仓; 旧实现按文件行号把追加恢复的动作当'新动作' → 双倍建仓)。"""
    m = _model(mid="mreplay", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})

    _model_trade(tmp_path, m, macc, "BUY", "600031", 10.0, 1000, record=False)
    macc.settle_t1()
    r = follow_model(str(tmp_path), "pam", m, last_prices={"600031": 10.0})
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    seeded_qty = uacc.state["positions"]["600031"]["qty"]
    assert seeded_qty >= 100
    res = deliver_pending_actions(tmp_path, m, {"600031": 10.0})
    assert res["delivered"] == 0
    uacc2 = PaperAccount(tmp_path, account_id=r["account_id"])
    assert uacc2.state["positions"]["600031"]["qty"] == seeded_qty


def test_recovery_preserves_ledger_order(tmp_path):
    """五轮P1-1复现②: A丢失B在场时, 恢复的A必须按账本序先于B投递(旧实现B→A)。"""
    m = _model(mid="morder2", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "quinn", m, last_prices={})

    _model_trade(tmp_path, m, macc, "BUY", "600032", 10.0, 400, name="A", record=False)
    _model_trade(tmp_path, m, macc, "BUY", "600033", 10.0, 400, name="B")
    res = deliver_pending_actions(tmp_path, m, {"600032": 10.0, "600033": 10.0})
    assert res["delivered"] == 2
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    codes_in_order = [t["code"] for t in uacc.state["trades"]]
    assert codes_in_order == ["600032", "600033"]


def test_ordered_delivery_stops_at_first_retryable_failure(tmp_path):
    """四轮P1-3: BUY暂时失败时, 其后的SELL不得被终态化(否则留下陈旧持仓)。"""
    m = _model(mid="morder", cap=30000.0)
    macc = _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "olga", m, last_prices={})
    acc_path = tmp_path / "paper" / f"{r['account_id']}.json"

    _model_trade(tmp_path, m, macc, "BUY", "600023", 10.0, 900)
    macc.settle_t1()
    _model_trade(tmp_path, m, macc, "SELL", "600023", 11.0, 900, as_of="2000-01-03")

    st = json.loads(acc_path.read_text(encoding="utf-8"))
    real_cash = st["cash"]
    st["cash"] = 0.0
    acc_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    res1 = deliver_pending_actions(tmp_path, m, {"600023": 11.0})
    assert res1["failed"] >= 1 and res1["delivered"] == 0

    st = json.loads(acc_path.read_text(encoding="utf-8"))
    st["cash"] = real_cash
    acc_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    res2 = deliver_pending_actions(tmp_path, m, {"600023": 11.0})
    assert res2["delivered"] >= 1
    uacc = PaperAccount(tmp_path, account_id=r["account_id"])
    pos = uacc.state["positions"].get("600023")

    if pos is not None:
        st = json.loads(acc_path.read_text(encoding="utf-8"))
        st["positions"]["600023"]["available_qty"] = st["positions"]["600023"]["qty"]
        acc_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        deliver_pending_actions(tmp_path, m, {"600023": 11.0})
        pos = PaperAccount(tmp_path, account_id=r["account_id"]).state["positions"].get("600023")
    assert pos is None


def test_legacy_actions_without_id_are_skipped(tmp_path):
    """无 action_id 的旧记录不重放(产生时已用旧直发路径投递过, 无法幂等)。"""
    m = _model(mid="mlegacy", cap=30000.0)
    _seed_model_account(tmp_path, m, {})
    r = follow_model(str(tmp_path), "leo", m, last_prices={})
    p = tmp_path / "model_actions" / f"{m.id}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"side": "BUY", "code": "600013", "price": 10.0, "qty": 900}) + "\n")
    res = deliver_pending_actions(tmp_path, m, {"600013": 10.0})
    assert res["delivered"] == 0
    assert not PaperAccount(tmp_path, account_id=r["account_id"]).state["positions"]


def test_follow_publishes_relation_only_after_account_ready(tmp_path):
    """P1-1: follows.json 发布时账户文件必须已存在(先建号后发布)。"""
    m = _model(mid="mrace")
    _seed_model_account(tmp_path, m, {"600006": (10.0, 500)})
    r = follow_model(str(tmp_path), "frank", m, last_prices={"600006": 10.0})
    follows = load_follows(tmp_path)
    assert follows["frank"]["account_id"] == r["account_id"]
    acc_file = tmp_path / "paper" / f"{r['account_id']}.json"
    assert acc_file.exists()
    saved = json.loads(acc_file.read_text(encoding="utf-8"))
    assert saved["initial_cash"] == 30000.0


def test_refollow_with_missing_account_rebuilds(tmp_path):
    m = _model(mid="mre")
    _seed_model_account(tmp_path, m, {"600007": (10.0, 500)})
    r1 = follow_model(str(tmp_path), "gina", m, last_prices={"600007": 10.0})
    acc_file = tmp_path / "paper" / f"{r1['account_id']}.json"
    acc_file.unlink()
    r2 = follow_model(str(tmp_path), "gina", m, last_prices={"600007": 10.0})
    assert r2.get("message") != "已在跟踪该模型"
    assert acc_file.exists()


def test_refollow_same_model_keeps_account(tmp_path):
    m = _model(mid="mkeep")
    _seed_model_account(tmp_path, m, {"600008": (10.0, 500)})
    r1 = follow_model(str(tmp_path), "hank", m, last_prices={"600008": 10.0})
    cash_before = PaperAccount(tmp_path, account_id=r1["account_id"]).state["cash"]
    r2 = follow_model(str(tmp_path), "hank", m)
    assert r2.get("message") == "已在跟踪该模型"
    assert PaperAccount(tmp_path, account_id=r1["account_id"]).state["cash"] == cash_before


def test_switch_model_resets_to_new_tier(tmp_path):
    m1, m2 = _model(mid="ma", cap=30000.0), _model(mid="mb", cap=200000.0)
    _seed_model_account(tmp_path, m2, {"600009": (5.0, 2000)})
    follow_model(str(tmp_path), "iris", m1, last_prices={})
    r2 = follow_model(str(tmp_path), "iris", m2, last_prices={"600009": 6.0})
    uacc = PaperAccount(tmp_path, account_id=r2["account_id"])
    assert uacc.state["initial_cash"] == 200000.0
    assert load_follows(tmp_path)["iris"]["model_id"] == "mb"


def test_switch_model_and_back_clears_stale_equity_curve(tmp_path):

    from app.services import equity_snapshot as eq
    m_a, m_b = _model(mid="mswA", cap=30000.0), _model(mid="mswB", cap=50000.0)

    r1 = follow_model(str(tmp_path), "walt", m_a, last_prices={})
    account_id = r1["account_id"]
    assert account_id == f"user_walt_{m_a.id}"
    eq.record(tmp_path, account_id, cash=30000.0, market_value=0.0,
              initial=30000.0, as_of="2026-07-28")
    eq.record(tmp_path, account_id, cash=0.0, market_value=90000.0,
              initial=30000.0, as_of="2026-07-29")
    assert (tmp_path / "equity" / f"{account_id}.jsonl").exists()

    follow_model(str(tmp_path), "walt", m_b, last_prices={})
    r3 = follow_model(str(tmp_path), "walt", m_a, last_prices={})
    assert r3["account_id"] == account_id

    assert not (tmp_path / "equity" / f"{account_id}.jsonl").exists(), \
        "切回同一 account_id 后, 上一世代权益曲线仍在 —— 会与新世代账户混读产生假回撤"
    assert eq.load(tmp_path, account_id) == []
    uacc = PaperAccount(tmp_path, account_id=account_id)
    assert uacc.state["initial_cash"] == 30000.0, "换绑资金档也必须正确重置为新模型的档位"


def test_total_asset_with_price_fallback(tmp_path):
    m = _model(mid="mtot")
    acc = _seed_model_account(tmp_path, m, {"600010": (10.0, 500)})

    assert abs(total_asset(acc, {}) - 30000.0) < 50

def test_seed_buys_carry_takeover_reason(tmp_path):

    from app.services.follow_engine import seed_follow_account
    m = _model("m_seed_reason")
    macc = PaperAccount(tmp_path, initial_cash=m.initial_capital,
                        account_id=f"model_{m.id}")
    macc.buy("600000", 10.0, 1000, as_of="2026-08-01", allow_history=True)
    uacc = PaperAccount(tmp_path, initial_cash=m.initial_capital,
                        account_id=f"user_u1_{m.id}")
    n = seed_follow_account(tmp_path, m, uacc, {"600000": 10.0}, macc=macc)
    assert n == 1
    seed_trades = [t for t in uacc.state["trades"] if t["side"] == "BUY"]
    assert seed_trades, "建仓回放没有产生成交"
    assert "开始跟随" in str(seed_trades[0].get("reason", "")), (
        f"建仓成交缺少接管说明: {seed_trades[0]}")
    assert seed_trades[0].get("seed_sync") is True, (
        "回归校验失败，请检查上方断言")
