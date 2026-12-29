from __future__ import annotations

import pytest

from app.services.paper_account import PaperAccount, normalize_as_of


def _acc(tmp_path, cash=100_000.0):
    return PaperAccount(str(tmp_path), initial_cash=cash)


@pytest.mark.parametrize("bad", ["0000", "not-a-date", "9999-99-99",
                                 "2026-13-40", "  ", "0"])
def test_buy_rejects_illegal_as_of(tmp_path, bad):
    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100, as_of=bad)
    assert r["status"] == "rejected" and r.get("terminal") is True
    assert not a.state["positions"], "非法as_of不该落进账本"
    assert not a.state["trades"]


@pytest.mark.parametrize("bad", ["0000", "not-a-date", "9999-99-99"])
def test_sell_rejects_illegal_as_of(tmp_path, bad):
    a = _acc(tmp_path)
    a.buy("600519", 10.0, 100, as_of="2026-07-01", allow_history=True)
    a.mark_available("600519")
    r = a.sell("600519", 11.0, 100, as_of=bad)
    assert r["status"] == "rejected" and r.get("terminal") is True

    assert a.state["positions"]["600519"]["qty"] == 100


def test_historical_date_rejected_by_default(tmp_path):

    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100, as_of="1970-01-01")
    assert r["status"] == "rejected" and r.get("terminal") is True


def test_historical_date_allowed_for_trusted_replay(tmp_path):
    """回放路径(allow_history=True)仍可写历史日期 —— 跟随投递补投旧动作是常态。"""
    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100, as_of="2026-01-05", allow_history=True)
    assert r["status"] == "ok"
    assert a.state["positions"]["600519"]["entry_date"] == "2026-01-05"


def test_future_date_rejected_even_with_allow_history(tmp_path):
    """未来日期**无论如何**拒绝: "9999-12-31" 买入会让 _settle_t1_locked 的
    字符串比较永远命不中 < today, 持仓永久冻结 —— 没有任何合法用途。"""
    a = _acc(tmp_path)
    for allow in (False, True):
        r = a.buy("600519", 10.0, 100, as_of="9999-12-31", allow_history=allow)
        assert r["status"] == "rejected", f"allow_history={allow} 时未来日期竟被接受"
    assert "600519" not in a.state["positions"]


def test_today_still_accepted_without_flag(tmp_path):

    from datetime import date as _d
    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100, as_of=_d.today().isoformat())
    assert r["status"] == "ok"


def test_legal_iso_date_still_works(tmp_path):
    """回归防呆: 合法日期该正常成交, 别把好路径也堵了。"""
    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100, as_of="2026-07-01", allow_history=True)
    assert r["status"] == "ok"
    assert r["trade"]["date"] == "2026-07-01"


def test_missing_as_of_defaults_to_today_unchanged(tmp_path):
    """空/None 默认今天 —— 这是既有行为, 不能被这次校验改变。"""
    from datetime import date
    a = _acc(tmp_path)
    r = a.buy("600519", 10.0, 100)
    assert r["status"] == "ok"
    assert r["trade"]["date"] == date.today().isoformat()


def test_t1_cannot_be_bypassed_via_illegal_as_of(tmp_path):

    a = _acc(tmp_path)
    buy_r = a.buy("600519", 10.0, 100, as_of="0000")
    assert buy_r["status"] == "rejected"
    sell_r = a.sell("600519", 11.0, 100, as_of="0000")
    assert sell_r["status"] == "rejected"


def test_normalize_as_of_helper():
    assert normalize_as_of(None)[0] is True
    assert normalize_as_of("")[0] is True

    assert normalize_as_of("2026-07-01")[0] is False
    assert normalize_as_of("2026-07-01", allow_history=True) == (True, "2026-07-01")
    assert normalize_as_of("9999-12-31", allow_history=True)[0] is False
    assert normalize_as_of("0000")[0] is False
    assert normalize_as_of("not-a-date")[0] is False
