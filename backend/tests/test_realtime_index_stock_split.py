'指数/股票实时行情必须分派到不同接口'
from __future__ import annotations


def test_get_realtime_quotes_dispatches_index_vs_stock(monkeypatch):
    import app.services.index_sources as isrc
    from app.data_providers import biying_provider as bp

    p = bp.BiyingProvider()
    calls = {"stock": [], "index": []}

    def fake_stock(syms):
        calls["stock"].append(list(syms))
        return [{"symbol": s, "last_price": 10.44} for s in syms]

    def fake_index(syms):
        calls["index"].append(list(syms))
        return [{"symbol": s, "last_price": 3990.0} for s in syms], "biying"

    monkeypatch.setattr(p, "get_quotes_dicts", fake_stock)
    monkeypatch.setattr(isrc, "index_realtime", fake_index)


    idx = p.get_realtime_quotes(["000001.SH"], "index")
    assert calls["index"] == [["000001.SH"]], "指数必须走指数源"
    assert calls["stock"] == [], "指数绝不能走股票 ssjy(撞码根源)"
    assert idx and idx[0]["last_price"] > 1000, "指数量级(~3990), 不是股票的10"

    calls["index"].clear()
    calls["stock"].clear()


    stk = p.get_realtime_quotes(["000001.SZ"], "stock")
    assert calls["stock"] == [["000001.SZ"]], "股票必须走股票接口"
    assert calls["index"] == [], "股票不该走指数源"
    assert stk and stk[0]["last_price"] < 100, "股票量级(~10)"
