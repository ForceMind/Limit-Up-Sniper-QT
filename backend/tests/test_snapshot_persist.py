from datetime import datetime

from app.services import market_snapshot as ms


def _rows(n=600):
    return [{"symbol": f"{i:06d}.SZ", "last_price": 10.0, "amount": 1e6, "volume": 1e4,
             "ext": {"change_pct": 1.5, "turnover_rate": 6.8}} for i in range(n)]


def test_persist_and_load_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.settings.data_dir", str(tmp_path))

    monkeypatch.setattr("app.services.trade_calendar.cn_now",
                        lambda: datetime(2026, 7, 24, 15, 5))
    ms._PERSIST_CACHE.update({"date": "", "rows": []})
    ms._persist_maybe(_rows())
    assert (tmp_path / "market_snapshot_last.parquet").exists()

    got = ms.load_persisted_snapshot("2026-07-24")
    assert len(got) == 600
    assert got[0]["ext"]["turnover_rate"] == 6.8

    ms._PERSIST_CACHE.update({"date": "", "rows": []})
    assert ms.load_persisted_snapshot("2026-07-23") == []


def test_persist_window_guard(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.settings.data_dir", str(tmp_path))
    p = tmp_path / "market_snapshot_last.parquet"

    monkeypatch.setattr("app.services.trade_calendar.cn_now",
                        lambda: datetime(2026, 7, 25, 15, 5))
    ms._persist_maybe(_rows())
    assert not p.exists()

    monkeypatch.setattr("app.services.trade_calendar.cn_now",
                        lambda: datetime(2026, 7, 24, 10, 30))
    ms._persist_maybe(_rows())
    assert not p.exists()

    monkeypatch.setattr("app.services.trade_calendar.cn_now",
                        lambda: datetime(2026, 7, 24, 15, 5))
    ms._persist_maybe(_rows(100))
    assert not p.exists()
