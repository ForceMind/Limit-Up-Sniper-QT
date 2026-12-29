from app.services.market_snapshot import is_a_share


def test_is_a_share_covers_stocks_only():
    for ok in ("600000", "601398.SH", "603501", "605009", "688111", "689009",
               "000001.SZ", "001979", "002594", "003816", "300750", "301003",
               "430047", "830799", "920000", "873169"):
        assert is_a_share(ok), f"应判为A股: {ok}"
    for bad in ("510300", "512880", "159915", "150001", "110059", "113050",
                "588000", "511990", "", "abc", "12345"):
        assert not is_a_share(bad), f"不应判为A股: {bad}"


def test_realtime_breadth_filters_non_stock(monkeypatch):
    """快照含ETF/基金时 breadth 只统计A股(与日线口径同源)。"""
    from app.services import market_snapshot as ms
    rows = ([{"symbol": f"{600000+i}.SH", "amount": 1e6,
              "ext": {"change_pct": 1.0, "turnover_rate": 2.0}} for i in range(600)]
            + [{"symbol": f"{510300+i}.SH", "amount": 1e6,
                "ext": {"change_pct": -1.0, "turnover_rate": 1.0}} for i in range(200)])
    monkeypatch.setattr(ms, "get_snapshot", lambda: rows)
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: 10.0)
    b = ms.realtime_breadth()
    assert b is not None
    assert b["total"] == 600
    assert b["up"] == 600 and b["down"] == 0


def test_breadth_follows_universe_config(monkeypatch, tmp_path):
    """配置真正生效(方案B第2步): 监控范围关掉创业板后, breadth 不再统计创业板。"""
    import json

    from app.services import market_snapshot as ms
    from app.services import universe as U
    U._cache.update(cfg=None, mtime=0.0)
    rows = ([{"symbol": f"{600000+i}.SH", "amount": 1e6,
              "ext": {"change_pct": 1.0, "turnover_rate": 2.0}} for i in range(600)]
            + [{"symbol": f"{300000+i}.SZ", "amount": 1e6,
                "ext": {"change_pct": -1.0, "turnover_rate": 1.0}} for i in range(300)])
    monkeypatch.setattr(ms, "get_snapshot", lambda: rows)
    monkeypatch.setattr(ms, "snapshot_age_s", lambda: 10.0)
    monkeypatch.setattr(ms, "_data_dir_hint", lambda: tmp_path)

    b1 = ms.realtime_breadth()
    assert b1["total"] == 900 and b1["down"] == 300

    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["monitor"]["boards"]["gem"] = False
    cfg["tradable"]["boards"]["gem"] = False
    assert U.save(tmp_path, cfg, actor="test")["status"] == "ok"
    b2 = ms.realtime_breadth()
    assert b2["total"] == 600 and b2["down"] == 0
    U._cache.update(cfg=None, mtime=0.0)
