from __future__ import annotations

import threading

import pytest

from app.services.paper_account import PaperAccount, validate_order


def _acc(tmp_path, cash=100000.0):
    return PaperAccount(str(tmp_path), initial_cash=cash)


def test_negative_qty_cannot_mint_cash(tmp_path):
    a = _acc(tmp_path, cash=1000)
    r = a.buy("600519", 10, -100)
    assert r["status"] == "rejected"
    a2 = _acc(tmp_path, cash=1000)
    assert a2.state["cash"] == 1000
    assert not a2.state["positions"]


def test_input_validation(tmp_path):
    a = _acc(tmp_path)
    assert a.buy("600519", 10, 150)["status"] == "rejected"
    assert a.buy("600519", float("inf"), 100)["status"] == "rejected"
    assert a.buy("600519", 0, 100)["status"] == "rejected"
    assert a.buy("bad;DROP", 10, 100)["status"] == "rejected"
    assert a.buy("600519", 10, 100)["status"] == "ok"


def test_validate_order_helper():
    assert validate_order("600519", 10.0, 100, "BUY")[0] is True
    assert validate_order(" sh600519 ", 10, 100, "BUY")[0] is False
    assert validate_order("600519.SH", 10, 100, "BUY")[0] is True
    assert validate_order("600519", 10, 50, "BUY")[0] is False
    assert validate_order("600519", 10, 50, "SELL")[0] is True
    assert validate_order("600519", 10, True, "BUY")[0] is False


def test_sell_not_exceed_available(tmp_path):
    a = _acc(tmp_path)
    a.buy("600519", 10, 100)
    assert a.sell("600519", 11, 100)["status"] == "rejected"


def test_destroy_removes_only_own_file(tmp_path):

    default = PaperAccount(str(tmp_path), account_id="account")
    default.buy("600519", 10, 100)
    assert default.path.exists()
    smoke = PaperAccount(str(tmp_path), account_id="smoke_abc123")
    smoke.buy("600000", 10, 100)
    assert smoke.path.exists()
    smoke.destroy()
    assert not smoke.path.exists()
    assert default.path.exists()
    reloaded = PaperAccount(str(tmp_path), account_id="account")
    assert "600519" in reloaded.state["positions"]


def test_smoke_flow_never_touches_default(tmp_path):
    """模拟 /api/paper/smoke_test 全流程: 默认账户现金/持仓/历史在自检前后必须逐字节一致。"""
    import uuid

    default = PaperAccount(str(tmp_path), account_id="account", initial_cash=500000.0)
    default.buy("600519", 10, 200)
    before = default.path.read_bytes()


    acc_id = "smoke_" + uuid.uuid4().hex[:12]
    acc = PaperAccount(str(tmp_path), account_id=acc_id, admission=False)
    code = f"9{uuid.uuid4().int % 100000:05d}"
    assert acc.buy(code, 10.00, 100, "SMOKE")["status"] == "ok"
    assert acc.sell(code, 10.00, 100)["status"] != "ok"
    acc.destroy()

    after = default.path.read_bytes()
    assert before == after, "冒烟自检改动了默认账户文件!"


def test_trade_records_time_when_provided(tmp_path):
    """成交记录带时间(评审: 用户端显示买卖时间点+分时标注)。"""
    a = _acc(tmp_path)
    a.buy("600519", 10, 100, at_time="10:32:00")
    buy = a.state["trades"][-1]
    assert buy["time"] == "10:32:00"

    a.buy("600000", 10, 100)
    assert "time" not in a.state["trades"][-1]


def test_concurrent_buys_no_double_spend(tmp_path):

    a = _acc(tmp_path, cash=1050)
    results = []

    def _buy():
        acc = PaperAccount(str(tmp_path), initial_cash=1050)
        results.append(acc.buy("600519", 10, 100)["status"])

    threads = [threading.Thread(target=_buy) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    final = PaperAccount(str(tmp_path), initial_cash=1050)
    assert final.state["cash"] >= 0, f"现金变负=双花! cash={final.state['cash']}"
    oks = results.count("ok")
    assert oks == 1, f"只该成交1手, 实际{oks}手(锁失效)"


def test_io_error_never_mints_cash(tmp_path, monkeypatch):
    """瞬时读取失败必须抛错, **绝不能返回初始现金** —— 那等于凭空印钱。"""
    from app.services import paper_account as pa

    acc = _acc(tmp_path, cash=1050)
    acc.buy("600519", 10, 100)
    left = acc.state["cash"]
    assert left < 100

    monkeypatch.setattr(pa.Path, "read_text",
                        lambda *a, **k: (_ for _ in ()).throw(PermissionError("被占用")))
    with pytest.raises(OSError, match="拒绝回退初始现金"):
        PaperAccount(str(tmp_path), initial_cash=1050).buy("600519", 10, 100)

    assert not (tmp_path / "paper" / "account.json.corrupt").exists()


def test_transient_io_error_recovers_by_retry(tmp_path, monkeypatch):
    """前几次读失败、之后成功 → 应重试成功, 不该惊动用户。"""
    from app.services import paper_account as pa

    _acc(tmp_path, cash=1050)._save()
    real = pa.Path.read_text
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("瞬时占用")
        return real(self, *a, **k)

    monkeypatch.setattr(pa.Path, "read_text", flaky)
    acc = PaperAccount(str(tmp_path), initial_cash=1050)
    assert acc.state["cash"] == 1050
    assert calls["n"] >= 3


def test_real_corruption_still_backs_up(tmp_path):
    '真损坏(JSON 解析不了)仍走备份'
    _acc(tmp_path, cash=1050)
    (tmp_path / "paper" / "account.json").write_text("{不是合法json", encoding="utf-8")
    acc = PaperAccount(str(tmp_path), initial_cash=1050)
    assert acc.state["cash"] == 0
    assert acc.state["_frozen"] is True
    assert (tmp_path / "paper" / "account.json.corrupt").exists()


def test_frozen_account_rejects_buy_and_sell(tmp_path):
    """冻结账户: buy/sell 一律终态拒绝, 不落盘(防止在虚构的空状态上继续交易,
    把损坏前的真实持仓/流水彻底覆盖冲掉)。"""
    _acc(tmp_path, cash=1050)
    (tmp_path / "paper" / "account.json").write_text("{不是合法json", encoding="utf-8")
    acc = PaperAccount(str(tmp_path), initial_cash=1050)

    r_buy = acc.buy("600519", 10.0, 100)
    assert r_buy["status"] == "rejected" and r_buy["terminal"] is True
    assert "冻结" in r_buy["reason"] or "核查" in r_buy["reason"]

    r_sell = acc.sell("600519", 10.0, 100)
    assert r_sell["status"] == "rejected" and r_sell["terminal"] is True


    assert not (tmp_path / "paper" / "account.json").exists()


def test_frozen_state_persists_across_new_instances_until_manual_recovery(tmp_path):
    '冻结态必须持续到人工核查后删除 .corrupt 备份为止, 不能只挡住第一次构造'
    _acc(tmp_path, cash=1050)
    (tmp_path / "paper" / "account.json").write_text("{不是合法json", encoding="utf-8")
    acc1 = PaperAccount(str(tmp_path), initial_cash=1050)
    assert acc1.state["_frozen"] is True


    acc2 = PaperAccount(str(tmp_path), initial_cash=1050)
    assert acc2.state["_frozen"] is True
    r = acc2.buy("600519", 10.0, 100)
    assert r["status"] == "rejected" and r["terminal"] is True


    (tmp_path / "paper" / "account.json.corrupt").unlink()
    acc3 = PaperAccount(str(tmp_path), initial_cash=1050)
    assert not acc3.state.get("_frozen")
    assert acc3.state["cash"] == 1050


def test_mutation_reverting_to_blank_reset_would_allow_trading_on_poisoned_state(tmp_path):

    import json as _json

    from app.services import paper_account as pa

    _acc(tmp_path, cash=1050)
    (tmp_path / "paper" / "account.json").write_text("{不是合法json", encoding="utf-8")

    def _pre_fix_load(self, initial_cash):
        p = self.path
        if not p.exists():
            return {"cash": initial_cash, "initial_cash": initial_cash,
                    "positions": {}, "trades": []}
        try:
            return _json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            try:
                p.replace(p.with_suffix(".json.corrupt"))
            except OSError:
                pass
            return {"cash": initial_cash, "initial_cash": initial_cash,
                    "positions": {}, "trades": []}

    orig = pa.PaperAccount._load
    try:
        pa.PaperAccount._load = _pre_fix_load
        acc = PaperAccount(str(tmp_path), initial_cash=1050)
        r = acc.buy("600519", 10.0, 100)
        assert r["status"] == "ok", "还原的修复前实现必须复现'能在损坏后继续交易', 否则本用例没测到点子上"
    finally:
        pa.PaperAccount._load = orig


    (tmp_path / "paper" / "account.json").unlink(missing_ok=True)
    (tmp_path / "paper" / "account.json.corrupt").unlink(missing_ok=True)
    _acc(tmp_path, cash=1050)
    (tmp_path / "paper" / "account.json").write_text("{不是合法json", encoding="utf-8")
    acc2 = PaperAccount(str(tmp_path), initial_cash=1050)
    r2 = acc2.buy("600519", 10.0, 100)
    assert r2["status"] == "rejected" and r2["terminal"] is True, "修复后应拒绝交易"


def test_save_uses_unique_tmp_per_thread(tmp_path):
    """tmp 文件名须带线程号: 固定名会让并发线程踩到彼此写了一半的临时文件。"""
    acc = _acc(tmp_path, cash=1050)
    acc._save()
    assert not (tmp_path / "paper" / "account.json.tmp").exists(), "还在用固定 tmp 名"
    assert not list((tmp_path / "paper").glob("*.tmp")), "tmp 未清理"


@pytest.mark.parametrize("run", range(3))
def test_concurrent_buys_repeated(tmp_path, run):
    """双花测试重复多轮 —— 原来只跑一次, 竞态靠运气才暴露。"""
    _acc(tmp_path, cash=1050)
    results = []

    def _buy():
        try:
            acc = PaperAccount(str(tmp_path), initial_cash=1050)
            results.append(acc.buy("600519", 10, 100)["status"])
        except OSError:
            results.append("io_error")

    threads = [threading.Thread(target=_buy) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    final = PaperAccount(str(tmp_path), initial_cash=1050)
    assert final.state["cash"] >= 0, f"现金变负=双花! cash={final.state['cash']}"
    assert results.count("ok") == 1, f"只该成交1手, 实际{results.count('ok')}手"


def test_peak_is_high_water_mark_and_seeds_from_initial(tmp_path):
    """高水位只升不降; 没有记录时按 `max(初始资金, 当前总资产)` 惰性播种。

    播种式就是**存量账户的迁移初值** —— 它让切换当刻的冻结/放行结论与旧口径(距初始
    净值)逐个相同: 不凭空冻结, 也不凭空解冻。
    """
    a = _acc(tmp_path, cash=100_000.0)
    assert "peak_asset" not in a.state, "空账户不该凭空写高水位"

    assert a.observe_equity(80_000.0) == 100_000.0
    assert a.observe_equity(130_000.0) == 130_000.0
    assert a.observe_equity(90_000.0) == 130_000.0
    b = PaperAccount(str(tmp_path), initial_cash=100_000.0)
    assert b.state["peak_asset"] == 130_000.0, "高水位没落盘 → 重启就退化回播种值"

    assert b.observe_equity(0.0) == 130_000.0


def test_peak_does_not_survive_reset(tmp_path):
    '重置后高水位必须消失'
    a = _acc(tmp_path, cash=100_000.0)
    a.observe_equity(200_000.0)
    a.reset()
    b = PaperAccount(str(tmp_path), initial_cash=100_000.0)
    assert "peak_asset" not in b.state
    assert b.observe_equity(100_000.0) == 100_000.0, "重置后仍带着旧世代峰值"


def test_peak_must_pass_the_save_boundary(tmp_path):
    '非有限数/非正数的高水位不得入库'
    a = _acc(tmp_path, cash=100_000.0)
    a.buy("600519", 10.0, 100)
    for bad in (float("nan"), float("inf"), -1.0, 0.0, "x"):
        a.state["peak_asset"] = bad
        with pytest.raises(ValueError):
            a._save()
    a.state.pop("peak_asset")
    a._save()
    b = PaperAccount(str(tmp_path), initial_cash=100_000.0)
    assert b.state["positions"], "校验把正常账户也写坏了"
