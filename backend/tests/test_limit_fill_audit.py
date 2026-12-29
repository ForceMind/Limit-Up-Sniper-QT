from __future__ import annotations

import datetime as dt
import json

import polars as pl

from app.api.remote.tasks.ops import limit_fill_audit


class _Ctx:
    task = "limit_fill_audit"

    def __init__(self, dd, **kw):
        self.dd = str(dd)
        self._kw = kw

    def q(self, k, d=None):
        return self._kw.get(k, d)


def _seed(tmp_path, trades, prev_closes, day=None, prev_day=None):
    day = day or dt.date.today()
    prev_day = prev_day or (day - dt.timedelta(days=1))
    kd = tmp_path / "kline_daily" / f"date={prev_day.isoformat()}"
    kd.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": list(prev_closes), "date": [prev_day.isoformat()] * len(prev_closes),
        "close": [float(v) for v in prev_closes.values()],
    }).write_parquet(kd / "part.parquet")
    (tmp_path / "paper").mkdir(exist_ok=True)
    (tmp_path / "paper" / "model_m_x.json").write_text(
        json.dumps({"cash": 1, "positions": {}, "trades": trades}, ensure_ascii=False),
        encoding="utf-8")
    return day


def test_flags_the_limit_up_fill_and_not_the_normal_one(tmp_path):

    day = _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "002716",
         "name": "测试股", "price": 10.96, "qty": 800, "source_action_id": "a1"},
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "600000",
         "name": "浦发银行", "price": 10.30, "qty": 100, "source_action_id": "a2"},
    ], {"002716": 10.0, "600000": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5))
    assert r["scanned"] == 2
    assert r["flagged_count"] == 1, f"应只命中涨停那笔: {r['flagged']}"
    hit = r["flagged"][0]
    assert hit["code"] == "002716" and hit["prev_close"] == 10.0
    assert hit["chg"] >= hit["limit_line"] and hit["action_id"] == "a1"
    assert day.isoformat() == hit["date"]


def test_board_line_follows_limit_rules_not_a_private_copy(tmp_path):

    _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "300750",
         "name": "宁德时代", "price": 11.0, "qty": 100, "source_action_id": "b1"},
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "600000",
         "name": "浦发银行", "price": 11.0, "qty": 100, "source_action_id": "b2"},
    ], {"300750": 10.0, "600000": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5))
    codes = {f["code"] for f in r["flagged"]}
    assert codes == {"600000"}, f"创业板 +10% 不该被判涨停: {r['flagged']}"


def test_missing_prev_close_goes_to_unknown_not_silently_dropped(tmp_path):
    """取不到前收的笔进 `unknown` 而不是被悄悄丢掉 —— "查不了"必须看得见。"""
    _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "999999",
         "name": "无数据", "price": 11.28, "qty": 100, "source_action_id": "c1"},
    ], {"600000": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5))
    assert r["flagged_count"] == 0
    assert r["unknown_count"] == 1 and r["unknown"][0]["code"] == "999999"
    assert r["unknown"][0]["why"]


def test_sell_side_and_out_of_window_are_not_scanned(tmp_path):
    """只扫买入, 且只扫窗口内的 —— 卖出与陈年成交不该混进来。"""
    old = (dt.date.today() - dt.timedelta(days=100)).isoformat()
    _seed(tmp_path, [
        {"side": "SELL", "date": dt.date.today().isoformat(), "code": "002716",
         "name": "湖南白银", "price": 11.28, "qty": 800, "source_action_id": "d1"},
        {"side": "BUY", "date": old, "code": "002716", "name": "湖南白银",
         "price": 11.28, "qty": 800, "source_action_id": "d2"},
    ], {"002716": 10.25})
    r = limit_fill_audit(_Ctx(tmp_path, days=5))
    assert r["scanned"] == 0 and r["flagged_count"] == 0


def test_code_filter_returns_full_detail_even_when_below_line(tmp_path):
    '`code` 过滤下, 未达线的买入也要出现在 `detail` 里(verdict=below_line)'
    _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "002716",
         "name": "测试股", "price": 11.28, "qty": 800, "source_action_id": "e1"},
    ], {"002716": 10.5})
    r = limit_fill_audit(_Ctx(tmp_path, days=5, code="002716"))
    assert r["flagged_count"] == 0, "11.28 相对前收10.5未达9.5%线, 不该被flag"
    assert "detail" in r and len(r["detail"]) == 1
    d = r["detail"][0]
    assert d["verdict"] == "below_line"
    assert d["prev_close"] == 10.5 and d["chg"] < d["limit_line"]


def test_code_filter_detail_includes_flagged_verdict(tmp_path):
    """`code` 过滤下, 达线的买入在 `detail` 里标 verdict=flagged, 与 `flagged`
    汇总列表里的记录一致(同一条数据两个视图, 不该对不上)。"""
    _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "002716",
         "name": "测试股", "price": 10.96, "qty": 800, "source_action_id": "f1"},
    ], {"002716": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5, code="002716"))
    assert r["flagged_count"] == 1
    assert r["detail"][0]["verdict"] == "flagged"
    assert r["detail"][0]["action_id"] == r["flagged"][0]["action_id"]


def test_code_filter_detail_marks_unknown_when_prev_close_missing(tmp_path):
    """`code` 过滤下, 取不到前收的买入在 `detail` 里标 verdict=unknown 且带 why。"""
    _seed(tmp_path, [
        {"side": "BUY", "date": dt.date.today().isoformat(), "code": "999999",
         "name": "无数据", "price": 11.28, "qty": 100, "source_action_id": "g1"},
    ], {"600000": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5, code="999999"))
    assert r["detail"][0]["verdict"] == "unknown" and r["detail"][0]["why"]


def test_code_filter_shows_all_matches_without_limit_truncation(tmp_path):
    """`code` 过滤时不受 `limit` 截断 —— 命中数天然很少, 截断会重现"查不出为什么"
    的问题(要看的恰恰可能是被截掉的那笔)。"""
    trades = [{"side": "BUY", "date": dt.date.today().isoformat(), "code": "002716",
              "name": "测试股", "price": 10.96, "qty": 100,
              "source_action_id": f"h{i}"} for i in range(5)]
    _seed(tmp_path, trades, {"002716": 10.0})
    r = limit_fill_audit(_Ctx(tmp_path, days=5, code="002716", limit=2))
    assert len(r["detail"]) == 5, "code过滤下不该被limit=2截断"


def test_mutation_private_9_5_line_would_misreport_chinext(tmp_path):

    price, prev = 11.0, 10.0
    chg = price / prev - 1
    assert chg >= 0.095, "变异前提: +10% 会越过私写的主板线"
    from app.services.limit_rules import limit_line
    assert chg < limit_line("300750"), "但按真源(创业板 19.5%)它不算涨停"
