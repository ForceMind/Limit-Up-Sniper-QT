'管理端模型运行数据只读接口(阶段2 的 `/runtime` 与 `/runtime_summary`)'
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.api import models_runtime as mr_api


@pytest.fixture(autouse=True)
def _clear_shared_caches():
    """市场统计与摘要缓存都是**进程级**的, 不清会跨用例串味。"""
    def _clear():
        from app.services import market_breadth, market_state, model_runtime_view
        market_breadth._cache.clear()
        market_state.invalidate()
        model_runtime_view._reset_market_cache()
        mr_api._reset_summary_cache()
    _clear()
    yield
    _clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = FastAPI()


    app.include_router(mr_api.router)
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    prices: dict[str, float] = {}

    def _fake_prices(_repo, codes):
        return {c: prices[c] for c in codes if c in prices}

    monkeypatch.setattr("app.services.price_lookup.last_close_prices", _fake_prices)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path,
                                 prices=prices, repo=app.state.repo)


def _make_model(dd, mid="m_rt0001abc", *, listed=True, status="active", cap=100_000.0,
                name="运行接口测试模型"):
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    m = QuantModel(id=mid, name=name, source="test",
                   genome=Genome(strategy_id="example_ma_golden_cross", params={},
                                 max_positions=5),
                   metrics=ModelMetrics(sharpe=1.1, n_trials=10),
                   window={"start": "2025-01-01", "end": "2026-06-30"},
                   status=status, listed=listed, initial_capital=cap)
    return ModelStore(str(dd)).save(m)


def _write_paper(dd, mid, *, trades, cash, positions, initial=100_000.0):
    """直接写模拟盘账本(只读侧读的就是这份 JSON)。不走 PaperAccount: 它给成交打的是
    **当天**日期, 而基准窗口要按固定日期断言。"""
    (dd / "paper").mkdir(exist_ok=True)
    (dd / "paper" / f"model_{mid}.json").write_text(json.dumps({
        "initial_cash": initial, "cash": cash, "positions": positions,
        "trades": trades}, ensure_ascii=False), encoding="utf-8")


def _write_equity(dd, mid, rows):
    (dd / "equity").mkdir(exist_ok=True)
    (dd / "equity" / f"model_{mid}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


_DATES = ["2026-07-01", "2026-07-02", "2026-07-03", "2026-07-06"]
_RETS = [0.02, -0.01, 0.03]


def _duck_repo(rows):

    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE kline_daily(date DATE, symbol VARCHAR, close DOUBLE)")
    con.executemany("INSERT INTO kline_daily VALUES (CAST(? AS DATE),?,?)", rows)
    return con


def _series_rows(symbols, dates, rets, base=100.0):
    rows = []
    for s in symbols:
        px = base
        for i, d in enumerate(dates):
            if i:
                px *= (1 + rets[i - 1])
            rows.append((d, s, float(px)))
    return rows


def _bench_env(env, mid="m_rt0001abc"):
    """一个模型: 07-01 建仓 / 07-03 卖出一笔, 现价使总收益恰为 +2%。"""
    env.repo.db = _duck_repo(_series_rows([f"60000{i}" for i in range(1, 6)],
                                          _DATES, _RETS))
    _make_model(env.dd, mid)
    _write_paper(env.dd, mid,
                 trades=[{"date": "2026-07-01", "side": "BUY"},
                         {"date": "2026-07-03", "side": "SELL", "realized_pnl": 500.0}],
                 cash=90_000.0,
                 positions={"600001": {"qty": 1000, "cost_amount": 10_000.0,
                                       "available_qty": 1000,
                                       "entry_date": "2026-07-01"}})
    env.prices["600001"] = 12.0
    return mid


def test_summary_route_registered_before_model_id():
    """真实 app 里 `/api/models/runtime_summary` 必须排在 `/{model_id}` 之前。"""
    from app.main import app
    paths = [getattr(r, "path", "") for r in app.routes]
    assert "/api/models/runtime_summary" in paths, "摘要路由没挂上"
    assert paths.index("/api/models/runtime_summary") < paths.index("/api/models/{model_id}"), (
        "runtime_summary 排在 /{model_id} 之后 —— 它会被当成 model_id 匹配掉, "
        "接口静默变成 404「模型不存在」")


def test_summary_not_swallowed_by_model_id_route(env):
    """端到端: 在两个 router 并存的 app 上, 摘要接口不能返回「模型不存在」。"""
    r = env.client.get("/api/models/runtime_summary")
    assert r.status_code == 200, r.text
    assert "items" in r.json()


def test_runtime_returns_single_model_entry_plus_toplevel_context(env):
    mid = _make_model(env.dd).id
    _write_paper(env.dd, mid, trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=90_000.0, positions={})
    body = env.client.get(f"/api/models/{mid}/runtime").json()

    for k in ("id", "name", "source", "status", "listed", "listed_at", "created_at",
              "initial_capital", "training", "live_metrics", "benchmark", "cash",
              "positions", "equity", "run", "decisions", "follow",
              "exposure_disclosure"):
        assert k in body, f"缺模型条目字段 {k}"
    assert body["id"] == mid

    for k in ("as_of", "market_regime", "benchmark_caliber", "excess_status_legend",
              "decision_audit_legend", "decision_scan", "warnings", "detail"):
        assert k in body, f"缺顶层上下文字段 {k}"
    assert body["detail"] is True, "详情接口必须是明细模式(带逐点曲线与决策原文)"
    assert "models" not in body and "count" not in body, "列表模式的壳不该留在单模型响应里"


def test_runtime_unknown_model_404(env):
    r = env.client.get("/api/models/m_nope/runtime")
    assert r.status_code == 404 and "模型不存在" in r.text


def test_runtime_equity_points_controls_curve_length(env):
    mid = _make_model(env.dd).id
    _write_paper(env.dd, mid, trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=100_000.0, positions={})
    _write_equity(env.dd, mid, [{"date": f"2026-07-{d:02d}", "total": 100_000.0 + d,
                                 "market_value": 0.0} for d in range(1, 11)])
    body = env.client.get(f"/api/models/{mid}/runtime?equity_points=3").json()
    assert body["equity"]["points"] == 10, "摘要要报**全部**点数"
    assert len(body["equity"]["curve"]) == 3, "曲线只给最近 N 点"
    assert body["equity"]["curve"][-1]["date"] == "2026-07-10"


def test_runtime_market_curve_matches_benchmark_market_return(env):
    """基准线与阶段表里的基准数**必须同源**: 末点 == benchmark.market_return。"""
    mid = _bench_env(env)
    body = env.client.get(f"/api/models/{mid}/runtime").json()
    b = body["benchmark"]
    assert b["available"] is True, b
    curve = body["market_curve"]
    assert curve is not None and body["market_curve_status"]["available"] is True
    assert [p["date"] for p in curve] == ["2026-07-02", "2026-07-03", "2026-07-06"]
    assert len(curve) == b["trading_days"]
    assert curve[0]["cum_return"] == pytest.approx(_RETS[0], abs=1e-9)
    assert curve[-1]["cum_return"] == pytest.approx(b["market_return"], abs=1e-9), (
        "基准线末点与 benchmark.market_return 对不上 —— 两条取数路径分叉了")
    assert body["market_curve_status"]["start"] == b["start"]


def test_runtime_market_curve_is_null_not_zero_without_quote_db(env):
    """没有行情库时基准线给 null + 原因, **不给 0/空列表** —— 0 会被画成一条平线。"""
    mid = _make_model(env.dd).id
    _write_paper(env.dd, mid, trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=100_000.0, positions={})
    body = env.client.get(f"/api/models/{mid}/runtime").json()
    assert body["market_curve"] is None, "取不到应为 null, 不是 []"
    st = body["market_curve_status"]
    assert st["available"] is False and st["reason"], "不可用必须带中文原因"
    assert any("市场" in w for w in body["warnings"]), body["warnings"]
    assert body["benchmark"]["market_return"] is None
    assert body["benchmark"]["excess"] is None


def _summary(env, **q):
    r = env.client.get("/api/models/runtime_summary", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_summary_item_has_list_page_fields_and_curve(env):
    mid = _make_model(env.dd).id
    _write_paper(env.dd, mid, trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=100_000.0, positions={})
    _write_equity(env.dd, mid, [{"date": f"2026-07-{d:02d}", "total": 100_000.0 + d,
                                 "market_value": 0.0} for d in range(1, 11)])
    body = _summary(env, equity_points=5)
    assert body["count"] == 1 and len(body["items"]) == 1
    it = body["items"][0]
    for k in ("id", "name", "source", "status", "listed", "listed_at",
              "initial_capital", "live_metrics", "benchmark", "equity", "follow", "run"):
        assert k in it, f"列表页缺字段 {k}"
    assert "excess" in it["benchmark"] and "excess_status" in it["benchmark"]
    assert "followers" in it["follow"] and "last_run_date" in it["run"]
    assert len(it["equity"]["curve"]) == 5, "迷你图要逐点曲线, 点数受 equity_points 控制"
    assert "decisions" not in it, "列表页不带决策明细(响应会被撑大一倍)"
    assert body["omitted"], "砍掉了什么必须说清楚"


def test_summary_excess_is_null_not_zero_without_benchmark(env):
    mid = _make_model(env.dd).id
    _write_paper(env.dd, mid, trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=100_000.0, positions={})
    it = _summary(env)["items"][0]
    b = it["benchmark"]
    assert b["available"] is False and b["reason"]
    assert b["excess"] is None and b["market_return"] is None, "缺基准不许用 0 冒充"
    assert b["excess_status"] == "unavailable"


def test_summary_listed_only_filter(env):
    _make_model(env.dd, "m_rtlisted01", listed=True)
    _make_model(env.dd, "m_rtcand0001", listed=False, status="candidate")
    assert _summary(env)["count"] == 2
    only = _summary(env, listed_only=True)
    assert only["count"] == 1 and only["items"][0]["id"] == "m_rtlisted01"
    assert only["listed_only"] is True


def test_summary_cache_hit_is_declared_and_fresh_bypasses(env):
    """缓存必须自报, 且 fresh=1 能旁路 —— 静默返回缓存就是撒谎。"""
    _make_model(env.dd, "m_rtcache001")
    first = _summary(env)
    assert first["cached"] is False and first["cache_age_seconds"] == 0.0
    second = _summary(env)
    assert second["cached"] is True, "60s 内第二次必须命中缓存"
    assert second["as_of"] == first["as_of"], "命中缓存时 as_of 必须是那份数据的时刻"
    assert second["cache_age_seconds"] >= 0.0 and second["cache_ttl_seconds"] == 60.0


    _make_model(env.dd, "m_rtcache002")
    assert _summary(env)["count"] == 1, "缓存期内不该重算"
    fresh = _summary(env, fresh=1)
    assert fresh["cached"] is False and fresh["count"] == 2
    assert _summary(env)["count"] == 2, "fresh 之后缓存应被刷新"


def test_summary_cache_key_separates_listed_only_and_points(env):
    _make_model(env.dd, "m_rtkey00001", listed=True)
    _make_model(env.dd, "m_rtkey00002", listed=False, status="candidate")
    assert _summary(env, listed_only=True)["count"] == 1
    both = _summary(env, listed_only=False)
    assert both["cached"] is False and both["count"] == 2, "不同参数不能共用一格缓存"
    assert _summary(env, equity_points=7)["cached"] is False


def _snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def test_all_four_endpoints_write_nothing(env):
    mid = _bench_env(env)
    _write_equity(env.dd, mid, [{"date": "2026-07-02", "total": 101_000.0,
                                 "market_value": 10_000.0}])
    before = _snapshot(env.dd)
    for url in (f"/api/models/{mid}/runtime", "/api/models/runtime_summary",
                f"/api/models/{mid}/trades", f"/api/models/{mid}/lifecycle"):
        assert env.client.get(url).status_code == 200, url
    assert _snapshot(env.dd) == before, "只读接口改动了 data_dir 下的文件"
