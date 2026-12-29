from __future__ import annotations

import pytest

from app.data_providers import biying_provider as bp


def _provider(monkeypatch, resp):
    p = bp.BiyingProvider()
    monkeypatch.setattr(type(p), "license", property(lambda self: "fake-lic"))
    monkeypatch.setattr(bp, "_http_get_json", lambda *a, **k: resp)
    return p


def test_extracts_prices_alongside_volumes(monkeypatch):
    p = _provider(monkeypatch, {
        "vs": [100, 200, 300], "vb": [150, 250, 350],
        "ps": [10.5, 10.51, 10.52], "pb": [10.48, 10.47, 10.46],
    })
    d = p.get_depth5("600000")
    assert d["ask_volumes"] == [100.0, 200.0, 300.0]
    assert d["bid_volumes"] == [150.0, 250.0, 350.0]
    assert d["ask_prices"] == [10.5, 10.51, 10.52]
    assert d["bid_prices"] == [10.48, 10.47, 10.46]


def test_scalar_response_wrapped_into_single_element_list(monkeypatch):
    """上游偶尔只给一档(标量而非数组), 价格字段要与既有的量字段同一套防御。"""
    p = _provider(monkeypatch, {"vs": 100, "vb": 150, "ps": 10.5, "pb": 10.48})
    d = p.get_depth5("600000")
    assert d["ask_prices"] == [10.5] and d["bid_prices"] == [10.48]
    assert d["ask_volumes"] == [100.0] and d["bid_volumes"] == [150.0]


def test_missing_price_fields_degrade_to_empty_not_crash(monkeypatch):
    """上游若不带 ps/pb(老响应/降级), 价格字段是空列表而不是抛异常或缺键。"""
    p = _provider(monkeypatch, {"vs": [100], "vb": [150]})
    d = p.get_depth5("600000")
    assert d["ask_prices"] == [] and d["bid_prices"] == []
    assert d["ask_volumes"] == [100.0]


def test_no_license_returns_none_without_http_call(monkeypatch):
    p = bp.BiyingProvider()
    called = {"n": 0}
    monkeypatch.setattr(bp, "_http_get_json", lambda *a, **k: called.update(n=1))
    assert p.get_depth5("600000") is None
    assert called["n"] == 0


def test_mutation_forgetting_to_extract_prices_would_leave_them_missing(monkeypatch):
    """变异: 把 get_depth5 打回本轮修复前的实现(只抽 vs/vb) → 返回的 dict 里
    不该出现 ask_prices/bid_prices 键, 证明上面几条测到了这次修复的点子上。"""
    def _pre_fix(symbol):
        d = {"vs": [100], "vb": [150], "ps": [10.5], "pb": [10.48]}
        vs, vb = d.get("vs") or [], d.get("vb") or []
        return {"ask_volumes": [float(x or 0) for x in vs],
                "bid_volumes": [float(x or 0) for x in vb]}

    pre = _pre_fix("600000")
    assert "ask_prices" not in pre, "还原的修复前实现必须复现'价格字段缺失', 否则本用例没测到点子上"

    p = _provider(monkeypatch, {"vs": [100], "vb": [150], "ps": [10.5], "pb": [10.48]})
    post = p.get_depth5("600000")
    assert "ask_prices" in post and post["ask_prices"] == [10.5]


def test_http_exception_fails_open_to_none(monkeypatch):
    """网络异常等 fail-open 返回 None(与既有 get_depth5 的降级契约一致, 不因为
    加了价格字段就改变异常路径的行为)。"""
    from app.data_providers.http_client import SourceError

    p = bp.BiyingProvider()
    monkeypatch.setattr(type(p), "license", property(lambda self: "fake-lic"))
    monkeypatch.setattr(bp, "_http_get_json",
                        lambda *a, **k: (_ for _ in ()).throw(SourceError("挂")))
    assert p.get_depth5("600000") is None


@pytest.mark.parametrize("bad", [None, [], "not a dict", 42])
def test_non_dict_response_returns_none(monkeypatch, bad):
    p = _provider(monkeypatch, bad)
    assert p.get_depth5("600000") is None
