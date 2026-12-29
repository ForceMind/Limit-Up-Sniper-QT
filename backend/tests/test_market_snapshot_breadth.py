'全市场实时快照 breadth 回归测试(item6)'
from __future__ import annotations

import app.services.market_snapshot as ms


def _snap(rows):
    """构造 mock provider 返回归一化快照行。"""
    class _P:
        name = "fake"

        def get_market_snapshot(self):
            return rows
    return _P()


def _row(code, pc, tr=1.0, amount=1_000_000.0):
    return {"symbol": code, "amount": amount, "ext": {"change_pct": pc, "turnover_rate": tr}}


def _patch(monkeypatch, rows):
    import app.data_providers.registry as reg
    monkeypatch.setattr(reg, "get_provider", lambda name=None: _snap(rows))
    ms._CACHE["rows"] = []
    ms._CACHE["ts"] = 0.0


def test_realtime_breadth_counts_and_units(monkeypatch):

    rows = [_row("600001.SH", 11.0, 8.0), _row("000002.SZ", -5.0, 3.0), _row("600003.SH", 3.5, 6.0)] * 200
    _patch(monkeypatch, rows)
    b = ms.realtime_breadth()
    assert b["total"] == 600
    assert b["up"] == 400 and b["down"] == 200 and b["flat"] == 0
    assert b["limit_up"] == 200
    assert b["strong_up"] == 400
    assert b["strong_down"] == 200
    assert abs(b["avg_pct"] - 0.0317) < 0.001
    assert b["source"] == "realtime_snapshot"

    assert b["total_amount"] == 600 * 1_000_000.0
    assert abs(b["avg_amount"] - 1_000_000.0) < 1e-6
    assert len(b["pct_decimal"]) == 600
    assert abs(max(b["pct_decimal"]) - 0.11) < 1e-9


def test_limit_threshold_by_board(monkeypatch):

    rows = ([_row("300001.SZ", 11.0)] * 200 + [_row("600001.SH", 11.0)] * 200
            + [_row("300002.SZ", 20.0)] * 200)
    _patch(monkeypatch, rows)
    b = ms.realtime_breadth()
    assert b["limit_up"] == 400


def test_thin_snapshot_returns_none(monkeypatch):

    _patch(monkeypatch, [_row("600001.SH", 5.0)] * 3)
    assert ms.realtime_breadth() is None


def test_empty_snapshot_returns_none(monkeypatch):
    _patch(monkeypatch, [])
    assert ms.realtime_breadth() is None


def test_ztgc_ladder_groups_by_boards(monkeypatch):
    """连板梯队(ztgc): 按连板数分组, change_pct转小数制, 高板在前。"""
    pool = [
        {"symbol": "000524.SZ", "code": "000524", "name": "南方控股", "change_pct": 10.05, "boards": 1},
        {"symbol": "000977.SZ", "code": "000977", "name": "浪潮信息", "change_pct": 10.0, "boards": 1},
        {"symbol": "600111.SH", "code": "600111", "name": "北方稀土", "change_pct": 10.0, "boards": 3},
    ]

    class _P:
        name = "fake"

        def get_limit_up_pool(self, d):
            return pool
    import app.data_providers.registry as reg
    monkeypatch.setattr(reg, "get_provider", lambda name=None: _P())
    ms._ZTGC_CACHE.clear()
    zl = ms.ztgc_ladder("2026-07-08")
    assert zl["count"] == 3
    assert zl["max_boards"] == 3
    assert [t["boards"] for t in zl["tiers"]] == [3, 1]
    assert zl["tiers"][0]["stocks"][0]["code"] == "600111"
    assert abs(zl["tiers"][1]["stocks"][0]["change_pct"] - 0.1005) < 1e-6
    assert zl["tiers"][1]["stocks"][0]["status"] == "limit_up"


def test_ztgc_ladder_empty(monkeypatch):
    class _P:
        name = "fake"

        def get_limit_up_pool(self, d):
            return []
    import app.data_providers.registry as reg
    monkeypatch.setattr(reg, "get_provider", lambda name=None: _P())
    ms._ZTGC_CACHE.clear()
    assert ms.ztgc_ladder("2026-07-08") is None


def test_promotion_rates_computes_from_history():
    """连板晋级率: 从 (n, base, advanced) 统计算 P(n+1|n)%。"""
    from types import SimpleNamespace

    from app.api import screener

    class _Res:
        def fetchall(self):

            return [(1, 100, 17), (3, 100, 45)]

    repo = SimpleNamespace(db=SimpleNamespace(execute=lambda *a, **k: _Res()),
                           execute_all=lambda sql, params=None: _Res().fetchall())
    screener._PROMO_CACHE["date"] = None
    rates = screener._promotion_rates(repo)
    assert rates[1] == 17.0
    assert rates[3] == 45.0
