from __future__ import annotations

from datetime import date

from app.services.paper_account import PaperAccount, _migrate_unsettled_lots


def _acc(tmp_path, **kw) -> PaperAccount:
    return PaperAccount(str(tmp_path), initial_cash=1_000_000.0, admission=False, **kw)


def test_batched_buys_track_separate_entry_dates(tmp_path):
    """同一代码分两天买入两笔, 结算必须分别判定, 不能互相覆盖。"""
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "2026-01-05",
            "unsettled_lots": [{"qty": 100, "entry_date": "2026-01-05"}],
        }
        acc._save()

    r = acc.buy("600000", 10.0, 100, as_of="2026-01-06", allow_history=True)
    assert r["status"] == "ok"
    pos = acc.state["positions"]["600000"]
    assert len(pos["unsettled_lots"]) == 2, "分批加仓的第二笔没有追加, 覆盖掉了第一笔"
    dates = sorted(lot["entry_date"] for lot in pos["unsettled_lots"])
    assert dates == ["2026-01-05", "2026-01-06"], f"两笔各自的建仓日没有分别保留: {dates}"


def test_earlier_batch_unlocks_independently_of_later_batch(tmp_path):
    '周一买100(到周二该解冻)+周二又买100(周二当天买入, 周二还没到期)——'
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 200, "available_qty": 0,
            "cost_amount": 2000.0, "entry_date": "2026-01-06",
            "unsettled_lots": [
                {"qty": 100, "entry_date": "2026-01-05"},
                {"qty": 100, "entry_date": "2026-01-06"},
            ],
        }
        acc._save()
    from unittest.mock import patch
    with patch("app.services.paper_account.date") as mock_date:
        mock_date.today.return_value = date(2026, 1, 6)
        mock_date.fromisoformat = date.fromisoformat
        changed = acc._settle_t1_locked()
    assert changed is True
    pos = acc.state["positions"]["600000"]
    assert pos["available_qty"] == 100, f"应只解冻周一那 100 股, 实际 {pos['available_qty']}"
    assert pos["unsettled_lots"] == [{"qty": 100, "entry_date": "2026-01-06"}], (
        "周二当天买入的这批应仍留在 unsettled_lots 里(还没到下一个交易日)")


def test_settlement_during_a_holiday_does_not_unlock_early(tmp_path):
    '`settle_t1()` 在**每次账户请求**都会被调(见 compat.py `_account_payload`),'
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "2026-02-13",
            "unsettled_lots": [{"qty": 100, "entry_date": "2026-02-13"}],
        }
        acc._save()
    from unittest.mock import patch
    with patch("app.services.paper_account.date") as mock_date:
        mock_date.today.return_value = date(2026, 2, 18)
        mock_date.fromisoformat = date.fromisoformat
        acc._settle_t1_locked()
    pos = acc.state["positions"]["600000"]
    assert pos["available_qty"] == 0, (
        "假期中途就解冻了 —— 说明按自然日而非交易日历判定, 把5个自然日误当成"
        "已经过了交易日")


def test_settlement_on_the_next_real_trading_day_after_the_holiday(tmp_path):
    '假期结束后第一个交易日解冻'
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "2026-02-13",
            "unsettled_lots": [{"qty": 100, "entry_date": "2026-02-13"}],
        }
        acc._save()
    from unittest.mock import patch
    with patch("app.services.paper_account.date") as mock_date:
        mock_date.fromisoformat = date.fromisoformat

        mock_date.today.return_value = date(2026, 2, 23)
        acc._settle_t1_locked()
        assert acc.state["positions"]["600000"]["available_qty"] == 0, \
            "02-23 仍是春节休市日, 解冻了说明日历又把它当成交易日"

        mock_date.today.return_value = date(2026, 2, 24)
        changed = acc._settle_t1_locked()
    assert changed is True
    assert acc.state["positions"]["600000"]["available_qty"] == 100


def test_migrate_old_shape_with_unsettled_remainder():
    pos = {"code": "600000", "qty": 300, "available_qty": 100,
          "cost_amount": 3000.0, "entry_date": "2026-01-05"}
    _migrate_unsettled_lots(pos)
    assert pos["unsettled_lots"] == [{"qty": 200, "entry_date": "2026-01-05"}]


def test_migrate_old_shape_fully_settled():
    """老数据里 available_qty == qty(早就全部解冻)时, 迁移不该无中生有造出锁定。"""
    pos = {"code": "600000", "qty": 300, "available_qty": 300,
          "cost_amount": 3000.0, "entry_date": "2026-01-05"}
    _migrate_unsettled_lots(pos)
    assert pos["unsettled_lots"] == []


def test_migrate_is_idempotent():
    """已经迁移过的仓位(已有该字段)不会被再次覆盖。"""
    pos = {"code": "600000", "qty": 100, "available_qty": 0,
          "unsettled_lots": [{"qty": 999, "entry_date": "毒药值不该被碰"}]}
    _migrate_unsettled_lots(pos)
    assert pos["unsettled_lots"] == [{"qty": 999, "entry_date": "毒药值不该被碰"}]


def test_old_shape_position_settles_correctly_end_to_end(tmp_path):
    '端到端: 一个纯老数据形状的账户(完全没有 unsettled_lots)也能被正确结算,'
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "老数据", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "2000-01-01",
        }
        acc._save()
    assert "unsettled_lots" not in acc.state["positions"]["600000"]
    changed = acc.settle_t1()
    pos = PaperAccount(str(tmp_path), account_id=acc.account_id, admission=False
                       ).state["positions"]["600000"]
    assert pos["available_qty"] == 100
    assert changed is None


def test_sell_still_only_consumes_aggregated_available_qty(tmp_path):
    """卖出逻辑不该变: 分批建仓, 只要 available_qty 够, 卖出正常成交, 不管
    unsettled_lots 里还剩什么。"""
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 200, "available_qty": 100,
            "cost_amount": 2000.0, "entry_date": "2026-01-06",
            "unsettled_lots": [{"qty": 100, "entry_date": "2026-01-06"}],
        }
        acc._save()
    r = acc.sell("600000", 12.0, 100)
    assert r["status"] == "ok"
    pos = acc.state["positions"]["600000"]
    assert pos["qty"] == 100 and pos["available_qty"] == 0


    assert pos["unsettled_lots"] == [{"qty": 100, "entry_date": "2026-01-06"}]


def test_sell_rejects_when_only_unsettled_qty_remains(tmp_path):
    """T+1 硬约束仍然生效: 全部持仓都还没解冻时, 卖出必须被拒绝。"""
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "2026-01-06",
            "unsettled_lots": [{"qty": 100, "entry_date": "2026-01-06"}],
        }
        acc._save()
    r = acc.sell("600000", 12.0, 100)
    assert r["status"] == "rejected"


def test_mark_available_clears_unsettled_lots_to_avoid_double_credit(tmp_path):
    """接管仓立即整仓可卖后, 若还留着旧的 unsettled_lots, 等它"到期"时
    _settle_t1_locked 会把这部分 qty 再加一次进 available_qty, 让可用量超过持仓量。"""
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": date.today().isoformat(),
            "unsettled_lots": [{"qty": 100, "entry_date": date.today().isoformat()}],
        }
        acc._save()
    acc.mark_available("600000")
    pos = acc.state["positions"]["600000"]
    assert pos["available_qty"] == 100
    assert pos["unsettled_lots"] == []

    for _ in range(3):
        acc.settle_t1()
    pos = PaperAccount(str(tmp_path), account_id=acc.account_id, admission=False
                       ).state["positions"]["600000"]
    assert pos["available_qty"] == 100, f"可用量超过了实际持仓量: {pos}"


def test_malformed_lot_entry_date_does_not_permanently_freeze(tmp_path):
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "脏数据", "qty": 100, "available_qty": 0,
            "cost_amount": 1000.0, "entry_date": "not-a-date",
            "unsettled_lots": [{"qty": 100, "entry_date": "not-a-date"}],
        }
        acc._save()
    changed = acc._settle_t1_locked()
    assert changed is True
    assert acc.state["positions"]["600000"]["available_qty"] == 100, (
        "建仓日是脏数据时应按已解冻处理, 不能让用户资产永久冻结")


def test_pending_entry_dates_alias_reflects_multiple_lots(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.api.compat import _account_payload
    from app.config import settings
    from app.services.paper_account import PaperAccount as PA
    monkeypatch.setattr(settings, "data_dir", tmp_path)


    monkeypatch.setattr(PA, "settle_t1", lambda self: None)
    acc = _acc(tmp_path)
    with acc._txn():
        acc.state["positions"]["600000"] = {
            "code": "600000", "name": "测试", "qty": 200, "available_qty": 0,
            "cost_amount": 2000.0, "entry_date": "2026-01-05",
            "unsettled_lots": [
                {"qty": 100, "entry_date": "2026-01-05"},
                {"qty": 100, "entry_date": "2026-01-06"},
            ],
        }
        acc._save()
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(repo=SimpleNamespace(
            store=SimpleNamespace(data_dir=tmp_path)))),
        state=SimpleNamespace(frontend_username=""), query_params={})
    body = _account_payload(req)
    pos = next(p for p in body["positions"] if p["code"] == "600000")
    assert pos["pending_entry_dates"] == ["2026-01-05", "2026-01-06"]
