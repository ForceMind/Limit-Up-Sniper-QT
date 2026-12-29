"""Synthetic paper ledger corrections."""
from __future__ import annotations

import json

import pytest

from app.services import suspended_sell_restore as ssr

_ONE = ssr._Expected("model_sample", "600001", "sample-sell", 400, 4005, "2024-03-11", 4194)
_PAIR = [ssr._Expected("model_pair", "600002", "first", 800, 8005, "2024-03-11", 8794),
         ssr._Expected("model_pair", "600001", "second", 900, 9005, "2024-03-11", 9894)]


@pytest.fixture(autouse=True)
def plan(tmp_path):
    target = tmp_path / "imports" / "paper_corrections.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps([vars(x) for x in [_ONE, *_PAIR]]))
    return target


def _buy_rec(**kw) -> dict:
    rec = dict(date="2024-03-11", side="BUY", code="600001", name="",
               price=10.0, qty=400, amount=4000.0, fee=5.0,
               time="11:00:00", source_action_id="sample-buy", reason="sample")
    rec.update(kw)
    return rec


def _sell_rec(**kw) -> dict:
    rec = dict(date="2024-03-12", side="SELL", code="600001", name="",
               price=10.5, qty=400, amount=4200.0, fee=6.0,
               realized_pnl=189.0, time="13:05:00", source_action_id=_ONE.sell_action_id,
               reason="sample", sell_ratio=1.0, model_qty_before=400)
    rec.update(kw)
    return rec


def _write_account(tmp_path, *, cash: float, trades: list[dict],
                   positions: dict | None = None, aid: str = _ONE.account_id):
    d = tmp_path / "paper"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{aid}.json"
    p.write_text(json.dumps({"cash": cash, "initial_cash": 30000.0,
                             "positions": positions or {}, "trades": trades},
                            ensure_ascii=False), encoding="utf-8")
    return p


def _read(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _run(tmp_path, aid: str = _ONE.account_id, **kw):
    return ssr.restore_suspended_sells(tmp_path, account_ids=[aid], **kw)


def test_restore_recovers_position_and_cash(tmp_path):
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    res = _run(tmp_path, dry_run=False)
    assert res["failed_n"] == 0 and res["restored_n"] == 1
    st = _read(p)
    pos = st["positions"]["600001"]

    assert set(pos) == {"code", "name", "qty", "available_qty", "cost_amount",
                        "entry_date", "unsettled_lots"}
    assert pos["qty"] == 400 and pos["available_qty"] == 400
    assert pos["cost_amount"] == pytest.approx(4005, abs=0.01)
    assert pos["entry_date"] == "2024-03-11"
    assert pos["unsettled_lots"] == []

    assert st["cash"] == pytest.approx(20_000.0 - 4194, abs=0.01)


def test_original_sell_record_untouched(tmp_path):
    """原始 SELL 记录保留不删、不改 —— 包括那个 +189.0 的 realized_pnl。"""
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    _run(tmp_path, dry_run=False)
    sells = [t for t in _read(p)["trades"] if t["side"] == "SELL"]
    assert len(sells) == 1 and sells[0] == _sell_rec(), "历史记录被改写了(明令禁止)"
    assert sells[0]["realized_pnl"] == 189.0


def test_reversal_record_shape(tmp_path):
    """冲正记录: BUY 方向、买回价=建仓成本/数量、零费用、无 realized_pnl。"""
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    _run(tmp_path, dry_run=False)
    rec = _read(p)["trades"][-1]
    assert rec["side"] == "BUY" and rec["code"] == "600001"
    assert "realized_pnl" not in rec, "冲正记录不该带盈亏语义"
    assert rec["fee"] == 0.0 and rec["fee_detail"]["total"] == 0.0
    assert rec["amount"] == pytest.approx(4005, abs=0.01)
    assert rec["price"] == pytest.approx(4005 / 400, abs=1e-4)
    assert rec["price"] != 11.0, "买回价必须按建仓成本反推, 不能用市价"
    assert rec["source_action_id"] == "restore_" + _ONE.sell_action_id
    assert rec["reversal_of"] == _ONE.sell_action_id
    assert "系统冲正" in rec["reason"] and "非真实市场交易" in rec["reason"]
    assert rec["date"] == "2024-03-12", "冲正记在误卖当日, 与被冲正的 SELL 同日成对"


def test_dry_run_writes_nothing(tmp_path):
    """默认 dry_run: 只试算, 一个字节都不落盘。"""
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    before = p.read_text(encoding="utf-8")
    res = _run(tmp_path)
    assert res["dry_run"] is True and res["restored_n"] == 1
    assert res["restored"][0]["applied"] is False
    assert res["restored"][0]["cost_amount"] == pytest.approx(4005, abs=0.01)
    assert p.read_text(encoding="utf-8") == before, "dry_run 竟然改了账户文件"


def test_insufficient_cash_aborts_account(tmp_path):
    """现金不够扣 ⇒ 该账户整体中止, 不写入、不扣成负数、如实报出差额。"""
    p = _write_account(tmp_path, cash=100.0, trades=[_buy_rec(), _sell_rec()])
    before = p.read_text(encoding="utf-8")
    res = _run(tmp_path, dry_run=False)
    assert res["restored_n"] == 0 and res["failed_n"] == 1
    f = res["failed"][0]
    assert f["account_id"] == _ONE.account_id and f["applied"] is False
    assert f["shortfall"] == pytest.approx(4194 - 100.0, abs=0.01)
    assert "现金不足" in f["reason"]
    st = _read(p)
    assert st["cash"] == 100.0 and not st["positions"]
    assert p.read_text(encoding="utf-8") == before


def test_partial_cash_does_not_apply_any_leg(tmp_path):
    """一个账户两笔、现金只够一笔 ⇒ 两笔都不做(账户是原子单元)。"""
    assert len(_PAIR) == 2
    trades = [
        _buy_rec(code="600002", price=10.0, qty=800, amount=8000, fee=5.0,
                 source_action_id="sample-buy"),
        _sell_rec(code="600002", price=11.0, qty=800, amount=8800, fee=6.0,
                  realized_pnl=789, model_qty_before=800,
                  source_action_id=_PAIR[0].sell_action_id),
        _buy_rec(code="600001", price=10.0, qty=900, amount=9000, fee=5.0,
                 source_action_id="sample-buy"),
        _sell_rec(code="600001", price=11.0, qty=900, amount=9900, fee=6.0,
                  realized_pnl=889, model_qty_before=900,
                  source_action_id=_PAIR[1].sell_action_id),
    ]

    p = _write_account(tmp_path, cash=15_000.0, trades=trades,
                       aid="model_pair")
    res = _run(tmp_path, aid="model_pair", dry_run=False)
    assert res["restored_n"] == 0 and res["failed_n"] == 1
    assert not _read(p)["positions"], "部分执行了 —— 账户不再是原子单元"


def test_both_legs_apply_when_cash_suffices(tmp_path):
    """同账户两笔都能做时, 两笔一起写入, 现金按两笔合计扣。"""
    trades = [
        _buy_rec(code="600002", price=10.0, qty=800, amount=8000, fee=5.0,
                 source_action_id="sample-buy"),
        _sell_rec(code="600002", price=11.0, qty=800, amount=8800, fee=6.0,
                  realized_pnl=789, model_qty_before=800,
                  source_action_id=_PAIR[0].sell_action_id),
        _buy_rec(code="600001", price=10.0, qty=900, amount=9000, fee=5.0,
                 source_action_id="sample-buy"),
        _sell_rec(code="600001", price=11.0, qty=900, amount=9900, fee=6.0,
                  realized_pnl=889, model_qty_before=900,
                  source_action_id=_PAIR[1].sell_action_id),
    ]
    p = _write_account(tmp_path, cash=60_000.0, trades=trades,
                       aid="model_pair")
    res = _run(tmp_path, aid="model_pair", dry_run=False)
    assert res["restored_n"] == 2 and res["failed_n"] == 0
    st = _read(p)
    assert st["positions"]["600002"]["qty"] == 800
    assert st["positions"]["600001"]["qty"] == 900
    assert st["cash"] == pytest.approx(60_000.0 - 8794 - 9894, abs=0.01)


def test_second_run_is_idempotent(tmp_path):
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    _run(tmp_path, dry_run=False)
    after_first = _read(p)
    res2 = _run(tmp_path, dry_run=False)
    assert res2["restored_n"] == 0 and res2["failed_n"] == 0
    assert res2["skipped_n"] == 1 and "已冲正" in res2["skipped"][0]["reason"]
    st = _read(p)
    assert st["cash"] == after_first["cash"], "第二次又扣了一遍钱"
    assert len(st["trades"]) == len(after_first["trades"]), "第二次又追加了记录"


@pytest.mark.parametrize(("mutate", "want"), [
    ({"qty": 1000}, "数量对不上"),
    ({"amount": 3000.0}, "应扣回现金对不上"),
    ({"realized_pnl": 999.0}, "建仓成本对不上"),
])
def test_cross_check_blocks_mismatch(tmp_path, mutate, want):
    p = _write_account(tmp_path, cash=20_000.0,
                       trades=[_buy_rec(), _sell_rec(**mutate)])
    res = _run(tmp_path, dry_run=False)
    assert res["restored_n"] == 0 and res["failed_n"] == 1
    assert want in res["failed"][0]["reason"]
    assert not _read(p)["positions"]


def test_entry_date_mismatch_blocks(tmp_path):
    p = _write_account(tmp_path, cash=20_000.0,
                       trades=[_buy_rec(date="2024-03-08"), _sell_rec()])
    res = _run(tmp_path, dry_run=False)
    assert res["failed_n"] == 1 and "建仓日对不上" in res["failed"][0]["reason"]
    assert not _read(p)["positions"]


def test_missing_sell_record_blocks(tmp_path):
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec()])
    res = _run(tmp_path, dry_run=False)
    assert res["failed_n"] == 1 and "找不到原始 SELL" in res["failed"][0]["reason"]
    assert not _read(p)["positions"]


def test_existing_position_blocks(tmp_path):
    """标的当前仍有持仓(比如后来又买回来了)⇒ 不自动合并, 交人工确认。"""
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()],
                       positions={"600001": {"code": "600001", "qty": 500,
                                             "available_qty": 500,
                                             "cost_amount": 1600.0,
                                             "entry_date": "2024-03-13",
                                             "unsettled_lots": []}})
    res = _run(tmp_path, dry_run=False)
    assert res["failed_n"] == 1 and "仍有持仓" in res["failed"][0]["reason"]
    assert _read(p)["positions"]["600001"]["qty"] == 500


def test_entry_date_uses_current_holding_leg(tmp_path):
    """建仓日取**当前这一段**持仓的起点: 中途清仓再买回, 用的是买回那次的日期。"""
    trades = [
        _buy_rec(date="2024-02-01", source_action_id="old_buy"),
        {"date": "2024-02-10", "side": "SELL", "code": "600001", "qty": 400,
         "amount": 3600.0, "fee": 11.0, "realized_pnl": 0.0,
         "source_action_id": "old_sell"},
        _buy_rec(), _sell_rec(),
    ]
    p = _write_account(tmp_path, cash=20_000.0, trades=trades)
    res = _run(tmp_path, dry_run=False)
    assert res["failed_n"] == 0
    assert _read(p)["positions"]["600001"]["entry_date"] == "2024-03-11"


def test_plan_validated_before_any_write(plan, tmp_path):
    assert ssr._read_plan(tmp_path) == [_ONE, *_PAIR]
    for bad in [vars(_ONE), dict(vars(_ONE), account_id="../outside"),
                dict(vars(_ONE), account_id="another", cash_back=float("nan"))]:
        plan.write_text(json.dumps([vars(_ONE), bad]))
        with pytest.raises(ValueError):
            _run(tmp_path, dry_run=False)


def test_result_reports_concurrency_precondition(tmp_path):
    """跨进程锁风险必须报给调用方, 不许静默假设"没人并发写"。"""
    _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    res = _run(tmp_path)
    assert res["warnings"] and "并发" in res["warnings"][0]
    assert "realized_pnl" in res["note"], "已知统计偏差必须写在返回体里"


def test_cash_ledger_reports_margin_even_when_sufficient(tmp_path):
    """现金台账**成功的账户也报** —— 只在失败时报余额, 等于让调用方靠"没报错"推断。"""
    _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    row = _run(tmp_path)["cash_ledger"][0]
    assert row["account_id"] == _ONE.account_id and row["legs"] == 1
    assert row["cash"] == pytest.approx(20_000.0, abs=0.01)
    assert row["need"] == pytest.approx(4194, abs=0.01)
    assert row["margin"] == pytest.approx(20_000.0 - 4194, abs=0.01)
    assert "余量充足" in row["status"]


def test_cash_ledger_reports_shortfall(tmp_path):
    _write_account(tmp_path, cash=100.0, trades=[_buy_rec(), _sell_rec()])
    row = _run(tmp_path)["cash_ledger"][0]
    assert row["margin"] == pytest.approx(100.0 - 4194, abs=0.01) and row["margin"] < 0
    assert "现金不足" in row["status"]


def test_mutation_without_idempotency_key_would_double_apply(tmp_path):
    """变异: 幂等键不存在(等价于当初没写这个键)⇒ 第二次又扣一遍钱 ⇒ 幂等用例变红。"""
    p = _write_account(tmp_path, cash=20_000.0, trades=[_buy_rec(), _sell_rec()])
    _run(tmp_path, dry_run=False)
    cash_after_first = _read(p)["cash"]
    st = _read(p)
    for t in st["trades"]:
        if str(t.get("source_action_id", "")).startswith("restore_"):
            t.pop("source_action_id")
    st["positions"] = {}
    p.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    _run(tmp_path, dry_run=False)
    assert _read(p)["cash"] < cash_after_first - 3_000, (
        "变异体没复现重复冲正 —— 幂等用例抓不住这个 bug")


def test_mutation_without_cash_check_would_go_negative(tmp_path):
    """变异: 去掉现金充足性检查 ⇒ 现金被扣成负数 ⇒ fail-closed 用例必须变红。"""
    _write_account(tmp_path, cash=100.0, trades=[_buy_rec(), _sell_rec()])
    naive = 100.0 - _ONE.cash_back
    assert naive < 0, "变异体没复现'扣成负数'"
    res = _run(tmp_path, dry_run=False)
    assert res["restored_n"] == 0, "现金闸没拦住"
