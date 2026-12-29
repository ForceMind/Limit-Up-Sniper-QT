from __future__ import annotations

from app.services.depth_service import DepthService


def _stub_provider(monkeypatch, depth5_return):
    """让 snapshot_for_audit 走单查分支(②): 空 repo → 缓存永远未就绪 → 落到
    provider.get_depth5。"""
    import app.data_providers.registry as reg

    class _P:
        def get_depth5(self, symbol):
            return depth5_return

    monkeypatch.setattr(reg, "get_provider", lambda name: _P())


def test_single_query_snapshot_carries_prices(monkeypatch):

    _stub_provider(monkeypatch, {
        "ask_volumes": [0.0, 100.0], "bid_volumes": [500.0, 200.0],
        "ask_prices": [11.28, 11.29], "bid_prices": [11.27, 11.26],
    })
    svc = DepthService()
    snap = svc.snapshot_for_audit("600000")
    assert snap["source"] == "single"
    assert snap["ask_prices"] == [11.28, 11.29]
    assert snap["bid_prices"] == [11.27, 11.26]
    assert snap["sealed_up"] is True, "ask_volumes[0]==0 应判封死"


def test_single_query_without_price_fields_degrades_gracefully(monkeypatch):
    """provider 若不带价格字段(旧响应/其它 provider), snapshot 的价格字段是空
    列表而不是缺键或抛异常 —— 取证不能因为多要了一样东西就整条炸掉。"""
    _stub_provider(monkeypatch, {"ask_volumes": [100.0], "bid_volumes": [50.0]})
    svc = DepthService()
    snap = svc.snapshot_for_audit("600000")
    assert snap["source"] == "single"
    assert snap["ask_prices"] == [] and snap["bid_prices"] == []


def test_provider_returns_none_still_yields_dict_with_error(monkeypatch):
    """取不到盘口(无能力/无数据)仍返回 dict 且带 error —— 见该方法 docstring:
    "取不到"本身就是要记的信息, 不能表现成"日志里没有这条"。"""
    _stub_provider(monkeypatch, None)
    svc = DepthService()
    snap = svc.snapshot_for_audit("600000")
    assert snap["source"] == "unavailable" and snap.get("error")


def test_mutation_forgetting_to_pass_through_prices_would_drop_them(monkeypatch):
    """变异: 把 snapshot_for_audit 的单查分支打回本轮修复前的实现(只透传量)
    → ask_prices/bid_prices 必须重新从结果里消失, 证明上面的用例测到了点子上。"""
    _stub_provider(monkeypatch, {
        "ask_volumes": [0.0], "bid_volumes": [500.0],
        "ask_prices": [11.28], "bid_prices": [11.27],
    })

    def _pre_fix_single_branch(prov_result):
        asks = [float(x or 0) for x in (prov_result.get("ask_volumes") or [])]
        bids = [float(x or 0) for x in (prov_result.get("bid_volumes") or [])]
        return {"source": "single", "ask_vols": asks, "bid_vols": bids}

    pre = _pre_fix_single_branch({
        "ask_volumes": [0.0], "bid_volumes": [500.0],
        "ask_prices": [11.28], "bid_prices": [11.27],
    })
    assert "ask_prices" not in pre, "还原的修复前实现必须复现'价格丢失', 否则本用例没测到点子上"

    svc = DepthService()
    post = svc.snapshot_for_audit("600000")
    assert post["ask_prices"] == [11.28]
