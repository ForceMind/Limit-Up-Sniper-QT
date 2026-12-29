"""合成行情下的涨跌停、盘口和模拟账本行为。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.backtest.intraday_features import (
    attach_day_index,
    find_entry_bar,
    is_limit_board_entry,
    prev_day_close,
)
from app.services.intraday_signal import _REASON_CN, _limit_up_gate, _reason_cn
from app.services.limit_rules import is_at_limit_up, limit_line


@pytest.mark.parametrize("sym,expect", [
    ("600000", 0.095), ("000001", 0.095),
    ("300001", 0.195), ("688001", 0.195),
    ("BJ.833333", 0.295), ("430047", 0.295),
])
def test_limit_line_by_board(sym, expect):
    assert limit_line(sym) == expect


def test_simulated_entry_uses_public_limit_rule(monkeypatch):
    def guard(price, previous, code):
        return price == 11.0 and previous == 10.0 and code == "600001"

    monkeypatch.setattr("app.services.limit_rules.is_at_limit_up", guard)
    bars = _bars(10.0, [(11.0, 11.0, 11.0, 11.0)])
    assert is_limit_board_entry(bars, 30, "600001") is True
    assert is_limit_board_entry(bars, 30, "600002") is False


def _bars(day_closes_prev: float, today_ohlc: list[tuple]) -> dict:
    """造两日分钟K: 昨日收在 `day_closes_prev`, 今日为给定 (o,h,l,c) 序列。

    """
    times, o, h, low, c = [], [], [], [], []
    t = datetime(2026, 1, 5, 9, 35)
    for _ in range(30):
        times.append(t); o.append(day_closes_prev); h.append(day_closes_prev)
        low.append(day_closes_prev); c.append(day_closes_prev)
        t += timedelta(minutes=5)
    t = datetime(2026, 1, 6, 9, 35)
    for (oo, hh, ll, cc) in today_ohlc:
        times.append(t); o.append(oo); h.append(hh); low.append(ll); c.append(cc)
        t += timedelta(minutes=5)
    return attach_day_index({"times": times, "open": o, "high": h, "low": low,
                             "close": c, "vol": [1000.0] * len(times)})


_SCENARIOS = [
    ("600001", 10.0, [(11.0, 11.0, 11.0, 11.0)] * 8),
    ("600002", 20.0, [(21.0, 22.0, 20.8, 22.0)] + [(22.0, 22.0, 22.0, 22.0)] * 7),
    ("600003", 30.0, [(32.8, 33.0, 32.1, 33.0), (33.0, 33.0, 33.0, 33.0),
                      (33.0, 33.0, 30.0, 31.0), (31.0, 31.1, 30.9, 31.0)]),
]

@pytest.mark.parametrize("code,prev_close,today", _SCENARIOS)
def test_limit_price_is_detected_across_multiple_bars(code, prev_close, today):
    """连续开于涨停价的任意一根分钟行情均可识别。"""
    b = _bars(prev_close, today)
    n_today = len(today)
    checked = 0
    for k in range(n_today):
        i = 30 + k
        assert prev_day_close(b, i) == pytest.approx(prev_close), "前收定位错了"
        at_limit_price = is_at_limit_up(b["open"][i], prev_close, code)
        if not at_limit_price:
            continue
        checked += 1
        assert is_limit_board_entry(b, i, code) is True, (
            f"{code} 第 {k} 根开于涨停价 {b['open'][i]} 却没判出涨停")
    assert checked >= 1, f"{code} 用例里没有涨停 bar, 前提不成立"


def test_old_shape_heuristic_would_have_missed_them():
    """把旧判据重放一遍 —— 证明它确实漏(不是我们臆想的失效机制)。"""
    for code, prev_close, today in _SCENARIOS:
        b = _bars(prev_close, today)
        missed = []
        for k in range(len(today)):
            i = 30 + k
            if not is_at_limit_up(b["open"][i], prev_close, code):
                continue
            old = b["high"][i] == b["low"][i] and b["close"][i] > b["close"][i - 1]
            if not old:
                missed.append(k)
        assert missed, f"{code}: 旧判据居然没漏? 那失效机制的判断就错了"


def test_find_entry_bar_keeps_entry_info_when_limit():
    """拒绝涨停买入时保留可供审计的入场信息。"""
    code, prev_close, today = _SCENARIOS[0]
    b = _bars(prev_close, today)
    dec = find_entry_bar(b, datetime(2026, 1, 6, 9, 36), 0, sym=code)
    assert dec["ok"] is False and dec["reason"] == "limit_board"
    assert dec.get("entry_i") is not None and dec.get("entry_price") == 11.0
    assert dec.get("entry_time")


def test_normal_bar_still_passes():
    """没涨停的正常 bar 不能被误杀(过滤器不是越严越好)。"""
    b = _bars(10.0, [(10.1, 10.3, 10.0, 10.2)] * 6)
    dec = find_entry_bar(b, datetime(2026, 1, 6, 9, 36), 0, sym="600000")
    assert dec["ok"] is True, f"正常bar被误杀: {dec}"


@pytest.fixture
def _queue_policy(monkeypatch):
    monkeypatch.setattr("app.services.limit_rules.LIMIT_UP_POLICY", "queue")


class _Depth:
    """假盘口。`entry`=批量缓存里的条目(None 表示缓存没这只); `probe`=按需单查结果。"""

    def __init__(self, entry, probe=None):
        self._entry = entry
        self._probe = probe
        self.probe_calls = 0

    def get_sealed_map(self, target_date: date, is_down: bool):
        return {"600001": self._entry} if self._entry is not None else {}

    def probe_limit_up_buyable(self, symbol: str):
        self.probe_calls += 1
        return self._probe


_DEC = {"ok": False, "reason": "limit_board", "entry_i": 31,
        "entry_price": 11.0, "entry_time": "09:40:00"}


def test_limit_up_with_ask_orders_is_buyable(_queue_policy):
    """启用盘口判断时，存在卖单应保留入场信息。"""
    got = _limit_up_gate("600001", dict(_DEC),
                         _Depth({"sealed": False, "vol": 12345, "ready": True}))
    assert got["ok"] is True and got["reason"] == ""
    assert got["limit_up_with_ask"] is True
    assert got["entry_price"] == 11.0, "放行时必须保留入场信息"


def test_sealed_limit_up_is_rejected(_queue_policy):
    """卖一为 0 = 真封死 ⇒ 买不进。"""
    got = _limit_up_gate("600001", dict(_DEC),
                         _Depth({"sealed": True, "vol": 99999, "ready": True}))
    assert got["ok"] is False and got["reason"] == "limit_sealed"


@pytest.mark.parametrize("depth,why", [
    (None, "盘口服务缺失"),
    (_Depth(None, probe=None), "缓存没有且按需单查也失败"),
    (_Depth({"sealed": None, "vol": None, "ready": True}, probe=None), "sealed 未确认"),
    (_Depth({"sealed": False, "vol": 1, "ready": False}, probe=None), "数据未就绪"),
])
def test_unknown_depth_fails_closed(depth, why, _queue_policy):
    """两级都取不到才拒(fail-closed) —— 把"不知道"当"能买"就是伪造成交。"""
    got = _limit_up_gate("600001", dict(_DEC), depth)
    assert got["ok"] is False, f"{why}: 竟然放行了"
    assert got["reason"] == "limit_depth_unknown"


def test_falls_back_to_on_demand_probe_when_cache_misses(_queue_policy):
    """盘口缓存未命中时查询提供方。"""
    d = _Depth(None, probe={"sealed": False, "ask1_vol": 8800.0})
    got = _limit_up_gate("600001", dict(_DEC), d)
    assert d.probe_calls == 1, "缓存 miss 却没有按需单查"
    assert got["ok"] is True and got["depth_source"] == "on_demand"
    assert got["ask1_vol"] == 8800.0


def test_on_demand_probe_sealed_is_rejected(_queue_policy):
    d = _Depth(None, probe={"sealed": True, "ask1_vol": 0.0})
    got = _limit_up_gate("600001", dict(_DEC), d)
    assert d.probe_calls == 1
    assert got["ok"] is False and got["reason"] == "limit_sealed"


def test_cache_hit_does_not_spend_a_network_call(_queue_policy):
    """缓存能判就别再打一次 HTTP —— 先便宜后昂贵。"""
    d = _Depth({"sealed": False, "vol": 123, "ready": True},
               probe={"sealed": True, "ask1_vol": 0.0})
    got = _limit_up_gate("600001", dict(_DEC), d)
    assert got["ok"] is True and got["depth_source"] == "batch_cache"
    assert d.probe_calls == 0, "缓存已能判定, 不该再按需单查"


def test_depth_service_exception_fails_closed(_queue_policy):
    class _Boom:
        def get_sealed_map(self, *a, **k):
            raise RuntimeError("盘口接口挂了")

    got = _limit_up_gate("600001", dict(_DEC), _Boom())
    assert got["ok"] is False and got["reason"] == "limit_depth_unknown"


@pytest.mark.parametrize("code", ["limit_sealed", "limit_depth_unknown"])
def test_new_reason_codes_have_chinese(code):
    """决策流水不许裸露英文控制码 —— 新增原因码必须在 _REASON_CN 里。"""
    assert code in _REASON_CN, f"{code} 缺中文映射"
    cn = _reason_cn(code)
    assert cn != code and any("一" <= ch <= "鿿" for ch in cn)


def test_default_policy_rejects_without_touching_depth():
    """默认策略下直接拒, 且**不花一次 HTTP 去查盘口** —— 查了也不改变结论。"""
    d = _Depth(None, probe={"sealed": False, "ask1_vol": 9999.0})
    got = _limit_up_gate("600001", dict(_DEC), d)
    assert got["ok"] is False and got["reason"] == "limit_board"
    assert d.probe_calls == 0, "策略是拒单, 不该再查盘口"


@pytest.mark.parametrize("sym,price,prev,expect_allow", [
    ("600001", 11.0, 10.0, False),
    ("600000", 10.50, 10.00, True),
    ("300001", 11.90, 10.00, True),
    ("300001", 12.00, 10.00, False),
])
def test_check_buy_policy(sym, price, prev, expect_allow):
    from app.services.limit_rules import check_buy
    got = check_buy(sym, price, prev)
    assert got["allow"] is expect_allow, f"{sym} {prev}→{price}: {got}"


def test_check_buy_allows_when_prev_close_missing():
    '拿不到前收时**放行**'
    from app.services.limit_rules import check_buy
    assert check_buy("600001", 11.0, 0.0)["allow"] is True
    assert check_buy("600001", 11.0, None)["allow"] is True


def test_runtime_ledger_rejects_limit_up_buy(tmp_path, monkeypatch):
    """`RuntimeLedger.buy` 是三条执行路径的唯一出口 —— 涨停闸收在这里, 一拦全拦。"""
    from app.services.model_runtime import RuntimeLedger
    from app.services.paper_account import PaperAccount
    from app.services.quant_models import Genome, ModelMetrics, QuantModel

    m = QuantModel(id="m_gate", name="闸门用例", source="test",
                   genome=Genome(strategy_id="s", params={}, holding_days=5,
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
                   initial_capital=100_000.0)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_gate")
    ledger = RuntimeLedger(str(tmp_path), m, acc)


    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({c: 10.0 for c in codes}, ""))
    res = ledger.buy("600001", 11.0, 1000, as_of="2026-01-06")
    assert res["status"] == "rejected" and res.get("at_limit") is True
    assert "涨停" in res["reason"]
    assert acc.state["trades"] == [], "被拒的单不该落账本"
    assert ledger.actions == [], "被拒的单不该进 outbox(否则跟随者会收到不存在的成交)"


def test_runtime_ledger_allows_normal_buy(tmp_path, monkeypatch):
    """没涨停的正常买入不受影响(闸门不能误杀)。"""
    from app.services.model_runtime import RuntimeLedger
    from app.services.paper_account import PaperAccount
    from app.services.quant_models import Genome, ModelMetrics, QuantModel

    m = QuantModel(id="m_gate2", name="闸门用例2", source="test",
                   genome=Genome(strategy_id="s", params={}, holding_days=5,
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
                   initial_capital=100_000.0)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_gate2")
    ledger = RuntimeLedger(str(tmp_path), m, acc)
    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({c: 10.0 for c in codes}, ""))
    res = ledger.buy("600000", 10.30, 100, as_of="2026-01-06")
    assert res["status"] == "ok", res
    assert len(acc.state["trades"]) == 1


def test_no_third_copy_of_the_shape_heuristic():
    '棘轮: 全仓不许再出现"high[i]==low[i] 且 close 涨"那套手写涨停判据'
    import re
    from pathlib import Path

    from tests.test_trade_time_recorded import _strip_comments_and_strings
    app = Path(__file__).resolve().parent.parent / "app"
    pat = re.compile(r'high"\]\[i\]\s*==\s*b\["low"\]\[i\]')
    hits = []
    for f in app.rglob("*.py"):


        if f.name == "intraday_features.py":
            continue
        src = _strip_comments_and_strings(f.read_text(encoding="utf-8"))
        for mo in pat.finditer(src):
            hits.append(f"{f.relative_to(app)}:{src[:mo.start()].count(chr(10)) + 1}")
    assert not hits, f"又出现手写涨停形状判据: {hits} —— 应调 is_limit_board_entry"


def test_prev_close_lookup_actually_reads_kline_parquet(tmp_path):
    """按日期边界从分区日线数据读取最近收盘价。"""
    import polars as pl

    from app.services.price_lookup import prev_closes_by_data_dir
    d = tmp_path / "kline_daily" / "symbol=000101"
    d.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["000101"] * 3,
        "date": ["2026-01-04", "2026-01-05", "2026-01-06"],
        "close": [9.0, 10.0, 11.0],
    }).write_parquet(d / "part.parquet")

    got = prev_closes_by_data_dir(tmp_path, ["000101"], "2026-01-06")
    assert got.get("000101") == 10.0, f"应取 01-05 的收盘(严格早于 as_of), 实际 {got}"
    got2 = prev_closes_by_data_dir(tmp_path, ["000101"], "2026-01-05")
    assert got2.get("000101") == 9.0
    assert prev_closes_by_data_dir(tmp_path, ["999999"], "2026-01-06") == {}


def _warn_ledger(tmp_path, mid="m_warn"):
    from app.services.model_runtime import RuntimeLedger
    from app.services.paper_account import PaperAccount
    from app.services.quant_models import Genome, ModelMetrics, QuantModel

    m = QuantModel(id=mid, name="告警用例", source="test",
                   genome=Genome(strategy_id="s", params={}, holding_days=5,
                                 max_positions=3, max_exposure_pct=1.0),
                   metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
                   initial_capital=100_000.0)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=f"model_{mid}")
    return RuntimeLedger(str(tmp_path), m, acc), acc


def test_ledger_rejects_when_prev_close_missing(tmp_path, caplog):
    """缺少昨收时模拟账本拒单，并保留可重试状态。"""
    import logging

    ledger, acc = _warn_ledger(tmp_path)
    with caplog.at_level(logging.WARNING):
        res = ledger.buy("600001", 11.0, 100, as_of="2026-01-06")
    assert res["status"] == "rejected", "盘中缺前收必须拒单, 不能盲下"
    assert res.get("terminal") is False, "数据可恢复 ⇒ 应可重试, 不是永久失败"
    assert res.get("prev_close_source") in ("error", "missing")
    assert acc.state["trades"] == [], "被拒的单不该落账本"
    assert ledger.actions == [], "被拒的单不该进 outbox"
    assert any("取不到前收" in r.getMessage() for r in caplog.records), \
        "缺前收却没有告警 —— 闸门会静默失效"


def test_ledger_allows_missing_prev_close_when_caller_opts_in(tmp_path):

    ledger, acc = _warn_ledger(tmp_path, "m_warn_allow")
    res = ledger.buy("600001", 11.0, 100, as_of="2026-01-06",
                     on_missing_prev_close="allow")
    assert res["status"] == "ok", "显式放行时应维持原行为"
    assert len(acc.state["trades"]) == 1


def test_prev_close_falls_back_to_minute_hint(tmp_path, monkeypatch, caplog):
    """日线查询失败时使用明确提供的分钟行情昨收。"""
    import logging

    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({}, "duckdb 挂了"))
    ledger, acc = _warn_ledger(tmp_path, "m_hint")
    with caplog.at_level(logging.WARNING):

        res = ledger.buy("600001", 11.0, 100, as_of="2026-01-06", prev_close_hint=10.0)
    assert res["status"] == "rejected" and res.get("at_limit") is True, \
        "第二源已给出前收, 涨停必须被拦住"
    assert res.get("prev_close_source") == "minute_hint"
    assert acc.state["trades"] == []
    assert any("回退分钟K" in r.getMessage() for r in caplog.records)


def test_mutation_single_source_would_let_the_limit_up_buy_through(tmp_path, monkeypatch):
    """显式允许缺失时，补齐昨收后仍拦截涨停。"""
    monkeypatch.setattr("app.services.price_lookup._query_prev_closes",
                        lambda dd, codes, before: ({}, "duckdb 挂了"))
    ledger, acc = _warn_ledger(tmp_path, "m_mut")

    res = ledger.buy("600001", 11.0, 100, as_of="2026-01-06",
                     on_missing_prev_close="allow")
    assert res["status"] == "ok", "变异没复现出'涨停单被放行', 用例失去意义"
    assert len(acc.state["trades"]) == 1

    ledger2, acc2 = _warn_ledger(tmp_path, "m_mut2")
    res2 = ledger2.buy("600001", 11.0, 100, as_of="2026-01-06", prev_close_hint=10.0)
    assert res2["status"] == "rejected" and acc2.state["trades"] == []


def test_is_at_limit_down_symmetry():

    from app.services.limit_rules import is_at_limit_down


    assert is_at_limit_down(9.00, 10.0, "600000") is True
    assert is_at_limit_down(9.10, 10.0, "600000") is False

    assert is_at_limit_down(8.00, 10.0, "300750") is True
    assert is_at_limit_down(8.20, 10.0, "300750") is False

    assert is_at_limit_down(9.0, 0.0, "600000") is False
    assert is_at_limit_down(0.0, 10.0, "600000") is False
