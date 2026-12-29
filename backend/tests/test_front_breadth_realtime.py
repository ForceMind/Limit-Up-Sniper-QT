'用户前端大盘概况改用实时全市场快照(与后台一致)'
from __future__ import annotations

from app.api.user_bff import snapshot as compat


class _FakeReq:
    class app:  # noqa: N801
        class state:  # noqa: N801
            repo = object()


def test_uses_realtime_when_snapshot_available(monkeypatch):
    import app.services.market_snapshot as ms
    monkeypatch.setattr(ms, "realtime_breadth", lambda: {
        "total": 5000, "up": 3000, "down": 1800,
        "limit_up": 40, "limit_down": 5,
    })
    monkeypatch.setattr(ms, "ztgc_ladder", lambda d: None)
    out = compat._market_breadth_snapshot(_FakeReq())
    assert out["source"] == "realtime"
    assert out["advance"] == 3000 and out["decline"] == 1800
    assert out["limit_up"] == 40 and out["strength"] == 60


def test_realtime_limit_up_uses_ztgc_when_available(monkeypatch):
    """涨停口径对齐后台: ztgc 真封板可用时覆盖快照 pc 近似。"""
    import app.services.market_snapshot as ms
    monkeypatch.setattr(ms, "realtime_breadth", lambda: {
        "total": 8578, "up": 5952, "down": 2365,
        "limit_up": 183, "limit_down": 711,
    })
    monkeypatch.setattr(ms, "ztgc_ladder", lambda d: {"count": 81})
    out = compat._market_breadth_snapshot(_FakeReq())
    assert out["limit_up"] == 81
    assert out["advance"] == 5952 and out["source"] == "realtime"


def test_falls_back_to_daily_when_no_snapshot(monkeypatch):
    import app.services.market_breadth as mb
    import app.services.market_snapshot as ms
    monkeypatch.setattr(ms, "realtime_breadth", lambda: None)
    monkeypatch.setattr(mb, "market_breadth", lambda repo, days=1: [{
        "date": "2026-07-13", "total": 5000, "up": 2000, "down": 2500,
        "limit_up": 10, "limit_down": 8,
    }])
    out = compat._market_breadth_snapshot(_FakeReq())
    assert out["source"] == "daily"
    assert out["as_of"] == "2026-07-13"
    assert out["advance"] == 2000 and out["decline"] == 2500


def test_realtime_thin_snapshot_falls_back(monkeypatch):

    import app.services.market_breadth as mb
    import app.services.market_snapshot as ms
    monkeypatch.setattr(ms, "realtime_breadth", lambda: None)
    monkeypatch.setattr(mb, "market_breadth", lambda repo, days=1: [])
    out = compat._market_breadth_snapshot(_FakeReq())
    assert out == {}
