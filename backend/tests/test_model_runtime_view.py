"""Model runtime read API tests for metrics, artifacts, and audit status."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services.paper_account import PaperAccount

_KEY = "test-remote-key"


@pytest.fixture(autouse=True)
def _clear_shared_caches():

    def _clear():
        from app.services import market_breadth, market_state, model_runtime_view
        market_breadth._cache.clear()
        market_state.invalidate()
        model_runtime_view._reset_market_cache()
    _clear()
    yield
    _clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)

    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    prices: dict[str, float] = {}
    calls: list[list[str]] = []

    def _fake_prices(_repo, codes):
        calls.append(list(codes))
        return {c: prices[c] for c in codes if c in prices}


    monkeypatch.setattr("app.services.price_lookup.last_close_prices", _fake_prices)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path,
                                 prices=prices, price_calls=calls,
                                 repo=app.state.repo, monkeypatch=monkeypatch)


def _call(env, **params) -> dict:
    r = env.client.post("/api/remote/task", json={"task": "model_runtime", **params},
                        headers={"X-API-Key": _KEY})
    assert r.status_code == 200, r.text
    return r.json()


def _make_model(data_dir, mid="m_rt1", *, cap=100_000.0, listed=False,
                status="running", dsr=0.0, dsr_evaluated=False, n_trials=1):
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    m = QuantModel(id=mid, name=f"运行面测试{mid}", source="test",
                   genome=Genome(strategy_id="example_ma_golden_cross", params={},
                                 max_positions=5, max_exposure_pct=0.8),
                   metrics=ModelMetrics(sharpe=1.25, n_trials=n_trials, dsr=dsr,
                                        dsr_evaluated=dsr_evaluated),
                   window={"start": "2025-01-01", "end": "2026-06-30"},
                   status=status, listed=listed, initial_capital=cap)
    return ModelStore(str(data_dir)).save(m)


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """data_dir 下每个文件的 (mtime_ns, size, 内容) —— 只读断言的证据。"""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_mtime_ns, st.st_size, p.read_bytes())
    return out


def test_returns_identity_training_live_run_follow_sections(env):
    m = _make_model(env.dd, listed=True, status="active", n_trials=390)
    acc = PaperAccount(str(env.dd), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    assert acc.buy("600000", 10.0, 1000)["status"] == "ok"
    env.prices["600000"] = 12.0

    row = _call(env)["models"][0]

    for k in ("id", "name", "source", "status", "listed", "strategy_id",
              "initial_capital", "created_at", "listed_at"):
        assert k in row, f"缺身份字段 {k}"
    assert row["id"] == m.id and row["listed"] is True

    tr = row["training"]
    for k in ("sharpe", "n_trials", "dsr", "dsr_significant", "dsr_evaluated",
              "data_start", "data_end"):
        assert k in tr, f"缺训练字段 {k}"
    assert tr["n_trials"] == 390 and tr["data_end"] == "2026-06-30"

    lm = row["live_metrics"]
    for k in ("valuation_status", "drawdown_source", "equity_days",
              "total_return", "max_drawdown", "n_trades", "n_orders"):
        assert k in lm, f"缺实盘字段 {k}"
    assert lm["valuation_status"] == "priced"

    pos = row["positions"]
    assert len(pos) == 1
    for k in ("code", "qty", "available_qty", "cost_amount", "entry_date", "name"):
        assert k in pos[0], f"缺持仓字段 {k}"
    assert pos[0]["code"] == "600000" and pos[0]["qty"] == 1000

    for k in ("run", "decisions", "follow", "equity"):
        assert k in row, f"缺 {k} 段"
    assert "last_run_date" in row["run"] and "ran_today" in row["run"]
    assert "followers" in row["follow"]
    assert "points" in row["equity"] and "first_date" in row["equity"]


def test_live_metrics_identical_to_direct_compute(env):
    """口径判据(结构性): 必须是**同一个函数**喂**同样的输入**, 不是"看起来差不多"。"""
    from app.services.live_metrics import compute
    m = _make_model(env.dd, mid="m_same")
    acc = PaperAccount(str(env.dd), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    acc.buy("600000", 10.0, 1000)
    env.prices["600000"] = 7.5

    row = _call(env)["models"][0]
    from app.services.quant_models import ModelStore
    direct = compute(str(env.dd), ModelStore(str(env.dd)).get(m.id),
                     last_prices={"600000": 7.5})
    assert row["live_metrics"] == direct, "与 live_metrics 真源不一致 = 口径分裂"

    no_price = compute(str(env.dd), ModelStore(str(env.dd)).get(m.id))
    assert direct["total_return"] < no_price["total_return"] - 0.02, \
        f"喂价与不喂价没差别, 断言无区分度: {direct} vs {no_price}"


def test_prices_fetched_in_one_batch(env):
    """两个模型各有持仓 → 只能打**一次**取价; 且必须把价喂进去(否则收益假 0)。"""
    for i, mid in enumerate(("m_b1", "m_b2")):
        m = _make_model(env.dd, mid=mid)
        acc = PaperAccount(str(env.dd), initial_cash=m.initial_capital,
                           account_id=f"model_{m.id}")
        acc.buy("60000%d" % i, 10.0, 1000)
        env.prices["60000%d" % i] = 5.0

    res = _call(env)
    assert len(env.price_calls) == 1, f"逐模型取价会打 N 次库: {env.price_calls}"
    assert sorted(env.price_calls[0]) == ["600000", "600001"]
    for row in res["models"]:
        assert row["live_metrics"]["total_return"] < -0.04, "没把现价喂进去"


def test_dsr_tri_state_passthrough(env):

    _make_model(env.dd, mid="m_yes", dsr=0.42, dsr_evaluated=True)
    _make_model(env.dd, mid="m_no", dsr=0.0, dsr_evaluated=False)
    _make_model(env.dd, mid="m_unknown", dsr=0.0, dsr_evaluated=None)

    got = {r["id"]: r["training"]["dsr_evaluated"] for r in _call(env)["models"]}
    assert got["m_yes"] is True
    assert got["m_no"] is False
    assert got["m_unknown"] is None, "存量'未知'被默认值洗成了'没算过'"


def test_model_id_filters_and_returns_detail(env):
    _make_model(env.dd, mid="m_one")
    _make_model(env.dd, mid="m_two")
    res = _call(env, model_id="m_one")
    assert [r["id"] for r in res["models"]] == ["m_one"]
    assert res["detail"] is True
    row = res["models"][0]
    assert isinstance(row["equity"]["curve"], list)
    assert isinstance(row["decisions"]["recent"], list)


def test_model_id_unknown_is_404(env):
    r = env.client.post("/api/remote/task",
                        json={"task": "model_runtime", "model_id": "m_nope"},
                        headers={"X-API-Key": _KEY})
    assert r.status_code == 404


def test_list_mode_omits_detail_and_says_so(env):
    """列表模式砍曲线/决策明细是**声明过的**取舍, 不能让调用方以为拿到了全部。"""
    _make_model(env.dd, mid="m_l1")
    res = _call(env)
    assert res["detail"] is False
    assert res["omitted"], "省略了内容却没说"
    row = res["models"][0]
    assert "curve" not in row["equity"], "列表模式不该带逐点曲线"
    assert "recent" not in row["decisions"], "列表模式不该带决策明细"

    assert set(row["equity"]) >= {"points", "first_date", "last_date"}
    assert set(row["decisions"]) >= {"total", "by_decision", "skip_reasons"}


def test_listed_only_filter(env):
    _make_model(env.dd, mid="m_on", listed=True, status="active")
    _make_model(env.dd, mid="m_off", listed=False)
    assert [r["id"] for r in _call(env, listed_only=True)["models"]] == ["m_on"]
    assert len(_call(env)["models"]) == 2


def test_run_markers_decisions_and_follows(env):
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    _make_model(env.dd, mid="m_run", listed=True, status="active")
    (env.dd / "model_runs.json").write_text(
        json.dumps({"m_run": ["2026-07-30", today]}), encoding="utf-8")
    (env.dd / "follows.json").write_text(json.dumps({
        "alice": {"model_id": "m_run", "consumed_ledger_idx": 7},
        "bob": {"model_id": "m_run"},
        "carol": {"model_id": "m_other"}}), encoding="utf-8")
    rows = [
        {"model_id": "m_run", "decision": "bought", "reason": "score 0.8 > 阈值", "code": "600000"},
        {"model_id": "m_run", "decision": "rejected", "reason": "gbdt_below_threshold"},
        {"model_id": "m_run", "decision": "rejected", "reason": "gbdt_below_threshold"},
        {"model_id": "m_run", "decision": "stale", "reason": "no_bar"},
        {"model_id": "m_other", "decision": "rejected", "reason": "board_permission"},
    ]
    (env.dd / "decision_log.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    row = _call(env, model_id="m_run")["models"][0]
    assert row["run"]["last_run_date"] == today
    assert row["run"]["ran_today"] is True
    d = row["decisions"]
    assert d["total"] == 4 and d["by_decision"]["rejected"] == 2

    assert d["skip_reasons"]["gbdt_below_threshold"] == 2
    assert d["skip_reasons"]["no_bar"] == 1
    assert "score 0.8 > 阈值" not in d["skip_reasons"], "bought 不是 skip"
    assert len(d["recent"]) == 4
    assert row["follow"]["followers"] == 2
    assert row["follow"]["cursors"]["alice"] == 7


def test_artifacts_reports_hash_mtime_bytes(env):

    import hashlib
    _make_model(env.dd, mid="m_art")
    raw = b"fake-npz-bytes"
    (env.dd / "bar_nn_weights.npz").write_bytes(raw)
    arts = _call(env)["artifacts"]["legacy_global_file"]
    a = arts["bar_nn_weights.npz"]
    assert a["exists"] is True
    assert a["bytes"] == len(raw)
    assert a["sha256"] == hashlib.sha256(raw).hexdigest()
    assert a["mtime"] > 0 and a["mtime_cn"].startswith("20")


def test_artifacts_missing_file_is_reported_not_crash(env):
    _make_model(env.dd, mid="m_art0")
    a = _call(env)["artifacts"]["legacy_global_file"]["bar_nn_weights.npz"]
    assert a["exists"] is False and a.get("sha256") is None


def test_equity_summary_and_curve_tail(env):
    from app.services import equity_snapshot
    m = _make_model(env.dd, mid="m_eq")
    for i in range(1, 8):
        equity_snapshot.record(str(env.dd), f"model_{m.id}", cash=100_000 + i * 100,
                               market_value=0, initial=100_000,
                               as_of=f"2026-07-{i:02d}")
    row = _call(env, model_id="m_eq", equity_points=3)["models"][0]["equity"]
    assert row["points"] == 7
    assert row["first_date"] == "2026-07-01" and row["last_date"] == "2026-07-07"
    curve = row["curve"]
    assert len(curve) == 3, "equity_points 取的是**最近** N 点"
    assert [c["date"] for c in curve] == ["2026-07-05", "2026-07-06", "2026-07-07"]
    assert curve[-1]["total"] == 100_700


def test_model_without_any_runtime_file_returns_empty_not_500(env):
    _make_model(env.dd, mid="m_bare")
    row = _call(env, model_id="m_bare")["models"][0]
    assert row["live_metrics"]["has_live"] is False
    assert row["positions"] == []
    assert row["equity"]["points"] == 0 and row["equity"]["curve"] == []
    assert row["decisions"]["total"] == 0 and row["decisions"]["recent"] == []
    assert row["run"]["last_run_date"] == "" and row["run"]["ran_today"] is False
    assert row["follow"]["followers"] == 0


def test_readonly_does_not_touch_any_file(env):
    """只读判据: 调用前后 data_dir 下文件的 mtime/内容全等, 且没有新文件。"""
    from app.services import equity_snapshot
    m = _make_model(env.dd, mid="m_ro", listed=True, status="active")
    acc = PaperAccount(str(env.dd), initial_cash=m.initial_capital,
                       account_id=f"model_{m.id}")
    acc.buy("600000", 10.0, 1000)
    env.prices["600000"] = 9.0
    equity_snapshot.record(str(env.dd), f"model_{m.id}", cash=1, market_value=2,
                           initial=100_000, as_of="2026-07-31")
    (env.dd / "model_runs.json").write_text(json.dumps({"m_ro": ["2026-07-31"]}),
                                            encoding="utf-8")
    (env.dd / "follows.json").write_text(json.dumps({"a": {"model_id": "m_ro"}}),
                                         encoding="utf-8")
    (env.dd / "decision_log.jsonl").write_text(
        json.dumps({"model_id": "m_ro", "decision": "bought", "reason": "x"}) + "\n",
        encoding="utf-8")
    (env.dd / "bar_nn_weights.npz").write_bytes(b"w")

    before = _snapshot_tree(env.dd)
    _call(env)
    _call(env, model_id="m_ro")
    after = _snapshot_tree(env.dd)
    assert set(after) == set(before), f"文件集合变了: {set(after) ^ set(before)}"
    assert after == before, "有文件被改写(只读查询面绝不能写)"


def test_readonly_on_corrupt_files_does_not_quarantine_them(env):
    '投毒: 损坏的账本文件不能因为"来看一眼"就被 rename 成 .corrupt'
    _make_model(env.dd, mid="m_bad")
    (env.dd / "paper").mkdir(exist_ok=True)
    (env.dd / "paper" / "model_m_bad.json").write_text("{坏掉的JSON", encoding="utf-8")
    (env.dd / "follows.json").write_text("[[[not json", encoding="utf-8")
    (env.dd / "model_runs.json").write_text("nope", encoding="utf-8")

    before = _snapshot_tree(env.dd)
    res = _call(env)
    after = _snapshot_tree(env.dd)
    assert not [k for k in after if k.endswith(".corrupt")], "损坏文件被隔离了 = 写了"
    assert after == before
    row = res["models"][0]
    assert row["live_metrics"]["has_live"] is False
    assert row["follow"]["followers"] == 0
    assert row["run"]["last_run_date"] == ""

    assert row["run"]["source_ok"] is False or res["warnings"], "损坏被静默吞了"


def _duck_repo(rows):
    '真 DuckDB 的 kline_daily'
    import duckdb
    con = duckdb.connect(":memory:")


    con.execute("CREATE TABLE kline_daily(date DATE, symbol VARCHAR, close DOUBLE)")
    con.executemany("INSERT INTO kline_daily VALUES (CAST(? AS DATE),?,?)", rows)
    return con


def _series_rows(symbols, dates, rets, base=100.0, overrides=None):
    """按"每只票每天涨跌幅相同"造行情 → 等权收益 = 那个涨跌幅, 期望值可手算。

    overrides: {(symbol, date): 收盘价} 用于制造除权跳变。
    """
    rows = []
    for s in symbols:
        px = base
        for i, d in enumerate(dates):
            if i:
                px *= (1 + rets[i - 1])
            v = (overrides or {}).get((s, d))
            if v is not None:
                px = float(v)
            rows.append((d, s, float(px)))
    return rows


def _write_paper(dd, mid, *, trades, cash, positions, initial=100_000.0):
    """直接写模拟盘账本(只读查询面读的就是这份 JSON, 与 live_metrics 同一读法)。

    不走 PaperAccount 是因为它给成交打的是**当天**日期, 而基准窗口要按固定日期断言。
    """
    (dd / "paper").mkdir(exist_ok=True)
    (dd / "paper" / f"model_{mid}.json").write_text(json.dumps({
        "initial_cash": initial, "cash": cash, "positions": positions,
        "trades": trades}), encoding="utf-8")


_DATES = ["2026-07-01", "2026-07-02", "2026-07-03", "2026-07-06"]
_RETS = [0.02, -0.01, 0.03]
_MAIN = [f"60000{i}" for i in range(1, 6)]


def _bench_env(env, *, symbols=None, extra_rows=(), ret_full=False):
    """一个模型: 07-01 建仓 / 07-03 卖出一笔, 现价使总收益恰为 +2%。"""
    from app.services import model_runtime_view
    syms = list(symbols or _MAIN)
    rows = _series_rows(syms, _DATES, _RETS)
    rows.extend(extra_rows)


    model_runtime_view._reset_market_cache()
    env.repo.db = _duck_repo(rows)
    _make_model(env.dd, mid="m_bm", listed=True, status="active")
    _write_paper(env.dd, "m_bm",
                 trades=[{"date": "2026-07-01", "side": "BUY"},
                         {"date": "2026-07-03", "side": "SELL", "realized_pnl": 500.0}],
                 cash=90_000.0,
                 positions={"600001": {"qty": 1000, "cost_amount": 10_000.0,
                                       "available_qty": 1000, "entry_date": "2026-07-01"}})
    env.prices["600001"] = 12.0
    res = _call(env, model_id="m_bm")
    return res if ret_full else res["models"][0]


def _expected(rets):
    v = 1.0
    for r in rets:
        v *= (1 + r)
    return v - 1


def test_benchmark_equal_weight_return_and_excess(env):
    res = _bench_env(env, ret_full=True)
    b = res["models"][0]["benchmark"]
    assert b["available"] is True, b

    assert b["start"] == "2026-07-01" and b["end"] == "2026-07-06"
    assert b["trading_days"] == 3
    assert b["market_return"] == pytest.approx(_expected(_RETS), abs=1e-6)
    assert b["model_return"] == pytest.approx(0.02, abs=1e-6)
    assert b["excess"] == pytest.approx(0.02 - _expected(_RETS), abs=1e-6)


    cal = res["benchmark_caliber"]
    assert "逐日等权" in cal and "首尾比" in cal, cal
    assert "残余偏差" in cal, "没说残余偏差 = 把截断当成了根治"


def test_benchmark_window_to_last_trade_is_separate(env):
    """模型停止成交后市场还在走, 两个窗口必须分开给, 不能混成一个数。"""
    b = _bench_env(env)["benchmark"]
    lt = b["to_last_trade"]
    assert lt["end"] == "2026-07-03" and lt["trading_days"] == 2
    assert lt["market_return"] == pytest.approx(_expected(_RETS[:2]), abs=1e-6)


def test_benchmark_not_polluted_by_ex_rights_crash(env):
    '⚠️核心用例: 除权日的假暴跌不得污染基准'
    clean = _bench_env(env)["benchmark"]


    poisoned = _series_rows(["600009"], _DATES, _RETS,
                            overrides={("600009", "2026-07-03"): 51.0})
    dirty = _bench_env(env, extra_rows=poisoned)["benchmark"]

    assert dirty["market_return"] == pytest.approx(clean["market_return"], abs=1e-9), \
        "除权跳变污染了基准 —— 按板块上限的截断没生效"
    assert dirty["excess"] == pytest.approx(clean["excess"], abs=1e-9)

    assert dirty["market_return_untrimmed"] < clean["market_return_untrimmed"] - 0.05, \
        f"未截断口径没被带偏, 说明这只票压根没进统计, 断言无效: {dirty}"

    assert dirty["dropped_rows"] == 1 and clean["dropped_rows"] == 0


def test_benchmark_board_cap_matches_the_four_rankings(env):
    '截断口径必须与四榜**同一套**板块上限(market_overview_builder._pct_cap)'
    import duckdb

    from app.services.market_overview_builder import _pct_cap
    from app.services.model_runtime_view import _BOARD_CAP_SQL, _SYM6_SQL
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t(symbol VARCHAR)")


    for sym in ("600001", "000002.SZ", "002415", "003816", "300750.SZ", "301029",
                "688981.SH", "689009", "830799", "430047.BJ", "920002", "830001",
                "400001"):
        con.execute("DELETE FROM t")
        con.execute("INSERT INTO t VALUES (?)", [sym])
        got = con.execute(
            f"SELECT {_BOARD_CAP_SQL} FROM (SELECT {_SYM6_SQL} AS sym6 FROM t)"
        ).fetchone()[0]
        assert got == pytest.approx(_pct_cap(sym)), \
            f"{sym}: SQL 上限 {got} != 四榜 _pct_cap {_pct_cap(sym)}"


def test_benchmark_drops_thin_days(env):
    """盘中未收盘的"薄数据日"(库里只有几只实时同步的票)必须剔除, 否则等权 = 几只票的噪声。

    与 market_breadth 同一条规则(总数低于窗口峰值 30% 且 <50 只即剔除)。
    """
    syms = [f"60{i:04d}" for i in range(200)]

    thin = [("2026-07-07", s, 200.0) for s in syms[:20]]
    b = _bench_env(env, symbols=syms, extra_rows=thin)["benchmark"]
    assert b["end"] == "2026-07-06", f"薄数据日进了基准: {b}"
    assert b["market_return"] == pytest.approx(_expected(_RETS), abs=1e-6)
    assert b["thin_days_dropped"] == 1


def test_benchmark_absent_is_explained_not_zero(env):
    """两种"给不出基准"的情形都必须**说出原因**, 不能返回 0 让人当成"跑平大盘"。"""

    _make_model(env.dd, mid="m_norepo")
    _write_paper(env.dd, "m_norepo", trades=[{"date": "2026-07-01", "side": "BUY"}],
                 cash=100_000.0, positions={})
    b = _call(env, model_id="m_norepo")["models"][0]["benchmark"]
    assert b["available"] is False and b["reason"] and b.get("market_return") is None


    env.repo.db = _duck_repo(_series_rows(_MAIN, _DATES, _RETS))
    _make_model(env.dd, mid="m_notrade")
    b2 = _call(env, model_id="m_notrade")["models"][0]["benchmark"]
    assert b2["available"] is False and "成交" in b2["reason"]


def test_benchmark_start_clipped_is_reported(env):
    """首笔成交早于行情覆盖起点 → 基准窗口被截短, 必须标出来(否则是拿短窗口冒充全程)。"""
    env.repo.db = _duck_repo(_series_rows(_MAIN, _DATES, _RETS))
    _make_model(env.dd, mid="m_early")
    _write_paper(env.dd, "m_early", trades=[{"date": "2025-01-05", "side": "BUY"}],
                 cash=100_000.0, positions={})
    b = _call(env, model_id="m_early")["models"][0]["benchmark"]
    assert b["available"] is True
    assert b["start_clipped"] is True, "窗口被行情覆盖截短却没说"
    assert b["start"] == "2026-07-01"


def test_benchmark_queries_market_once_for_all_models(env):
    """列表模式 100 个模型窗口重叠 —— 行情只许扫**一趟**(不是每模型一趟)。"""
    con = _duck_repo(_series_rows(_MAIN, _DATES, _RETS))
    calls = []

    class _Spy:
        def execute(self, sql, *a, **k):
            if "kline_daily" in str(sql):
                calls.append(str(sql))
            return con.execute(sql, *a, **k)

    env.repo.db = _Spy()
    for i in range(6):
        _make_model(env.dd, mid=f"m_many{i}")
        _write_paper(env.dd, f"m_many{i}",
                     trades=[{"date": _DATES[i % 3], "side": "BUY"}],
                     cash=100_000.0, positions={})
    res = _call(env)
    from app.services.model_runtime_view import _MARKET_SQL
    bench = [s for s in calls if s == _MARKET_SQL]
    assert len(bench) == 1, f"逐模型扫行情: {len(bench)} 次"


    assert len(calls) <= 3, f"打库次数不该随模型数增长: {len(calls)}"
    assert all(r["benchmark"]["available"] for r in res["models"])


def test_market_regime_reuses_market_state_not_a_second_path(env):
    '必须复用 services/market_state(intraday_signal:184 走的就是它)'
    import app.services.market_state as ms
    seen = []

    def _spy(repo, data_dir, **kw):
        seen.append(repo)
        return {"intraday_gate": {"regime": "weak", "open_allowed": False,
                                  "median_chg_5d": -0.55, "up_down_ratio_5d": 0.61,
                                  "data_status": "ready", "label": "弱市·暂停开仓",
                                  "rule": "哨兵规则文本"},
                "nn_gate": {"exposure": 0.2, "data_status": "ready", "label": "降仓至20%"}}
    env.monkeypatch.setattr(ms, "get_state", _spy)

    _make_model(env.dd, mid="m_reg")
    mr = _call(env)["market_regime"]
    assert seen, "根本没调 market_state"
    assert mr["intraday_gate"]["regime"] == "weak"
    assert mr["intraday_gate"]["open_allowed"] is False
    assert mr["intraday_gate"]["rule"] == "哨兵规则文本"

    assert mr["intraday_gate"]["median_chg_5d"] == -0.55
    assert mr["intraday_gate"]["up_down_ratio_5d"] == 0.61

    assert mr["nn_gate"]["exposure"] == 0.2


def test_market_regime_flip_date_is_honest_about_not_being_computable(env):

    _make_model(env.dd, mid="m_flip")
    mr = _call(env)["market_regime"]
    assert "last_flip_date" in mr
    if mr["last_flip_date"] is None:
        assert mr.get("last_flip_note"), "给了 null 却不说为什么"


def test_market_regime_unavailable_does_not_look_like_green_light(env):
    """取不到状态时 open_allowed 必须是 None, 绝不能是 True ——
    "未知"被展示成"正常放行"正是 market_state 模块头点名禁止的那件事。"""
    import app.services.market_state as ms

    def _boom(*a, **k):
        raise RuntimeError("库挂了")
    env.monkeypatch.setattr(ms, "get_state", _boom)
    _make_model(env.dd, mid="m_regerr")
    mr = _call(env)["market_regime"]
    assert mr.get("available") is False and mr.get("reason")
    assert mr.get("intraday_gate", {}).get("open_allowed") is None


def _make_kind(dd, mid, strategy_id):
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    return ModelStore(str(dd)).save(QuantModel(
        id=mid, name=mid, source="test",
        genome=Genome(strategy_id=strategy_id, params={}, max_positions=5,
                      max_exposure_pct=0.8),
        metrics=ModelMetrics(sharpe=1.0, n_trials=1),
        status="running", listed=True, initial_capital=100_000.0))


@pytest.fixture
def audit_provider(monkeypatch):
    name = "example_runtime_audit_provider"
    package = types.ModuleType(name)
    package.__path__ = []
    monkeypatch.setitem(sys.modules, name, package)
    for component in ("intraday_signal", "bar_nn_server"):
        module = types.ModuleType(f"{name}.{component}")
        module.AUDIT_WRITER = f"{component}.audit_example"
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", name)


def test_decisions_zero_distinguishes_no_wiring_from_no_decisions(env, audit_provider):
    """同样是 0, 必须分得出"这条路径不写审计" vs "写了但没决策"。"""
    _make_kind(env.dd, "m_intra", "intraday_news")
    _make_kind(env.dd, "m_nn", "bar_nn_portfolio")
    _make_kind(env.dd, "m_daily", "example_ma_golden_cross")

    res = _call(env)
    got = {r["id"]: r["decisions"] for r in res["models"]}
    assert all(d["total"] == 0 for d in got.values())

    legend = res["decision_audit_legend"]
    assert {d["audit_status"] for d in got.values()} <= set(legend)
    assert "不代表没有决策" in legend["not_wired"]

    assert got["m_intra"]["audit_wired"] is True
    assert got["m_intra"]["audit_status"] == "wired_no_decisions"
    assert got["m_nn"]["audit_wired"] is True

    assert got["m_daily"]["audit_wired"] is False
    assert got["m_daily"]["audit_status"] == "not_wired"

    assert got["m_intra"]["audit_status"] != got["m_daily"]["audit_status"]

    assert "intraday_signal" in got["m_intra"]["exec_path"]
    assert "bar_nn_server" in got["m_nn"]["exec_path"]
    assert got["m_daily"]["audit_writer"] == ""


def test_unconfigured_model_does_not_claim_active_audit(env):
    _make_kind(env.dd, "m_without_provider", "intraday_news")
    d = _call(env, model_id="m_without_provider")["models"][0]["decisions"]
    assert d["audit_wired"] is False and d["audit_status"] == "not_wired"
    assert d["total"] == 0 and d["audit_writer"] == ""


def test_decisions_with_records_reports_has_decisions(env, audit_provider):
    _make_kind(env.dd, "m_hasdec", "intraday_news")
    (env.dd / "decision_log.jsonl").write_text(json.dumps(
        {"model_id": "m_hasdec", "decision": "rejected", "reason": "示例信号未通过校验"}
    ) + "\n", encoding="utf-8")
    d = _call(env, model_id="m_hasdec")["models"][0]["decisions"]
    assert d["total"] == 1 and d["audit_status"] == "has_decisions"


def test_audit_wiring_table_matches_the_source_code(env):
    '棘轮: 接线表是**静态代码事实**的快照, 源码变了这里必须跟着变'
    from pathlib import Path

    from app.services import model_runtime_view as mv
    root = Path(mv.__file__).parent
    for module_name, wired in mv._AUDIT_WIRING_EVIDENCE.items():
        src = (root / f"{module_name}.py").read_text(encoding="utf-8")
        if wired is None:

            assert "private_model_" in src
            continue
        has = "log_decision(" in src
        assert has is wired, \
            f"{module_name}.py 里 log_decision 调用={has}, 接线表却写 {wired} —— 表过期了"


_RETS_DOWN = [-0.04, -0.04, -0.03]


def _exp_env(env, *, trades, cash, positions, rets=None, prices=None,
             snapshots=(), mid="m_exp", initial=100_000.0):
    """一个模型 + 一套行情 + 可选的逐日权益快照 → 返回它的 benchmark 段。"""
    from app.services import equity_snapshot, model_runtime_view
    model_runtime_view._reset_market_cache()
    env.repo.db = _duck_repo(_series_rows(_MAIN, _DATES, rets or _RETS))
    _make_model(env.dd, mid=mid, listed=True, status="active", cap=initial)
    _write_paper(env.dd, mid, trades=trades, cash=cash, positions=positions,
                 initial=initial)
    env.prices.update(prices or {})
    for s in snapshots:
        equity_snapshot.record(str(env.dd), f"model_{mid}", cash=s["cash"],
                               market_value=s["mv"], initial=initial, as_of=s["date"])
    return _call(env, model_id=mid)["models"][0]["benchmark"]


def _buy(date, code="600001", qty=1000, price=10.0, fee=0.0):
    return {"date": date, "side": "BUY", "code": code, "qty": qty, "price": price,
            "amount": round(price * qty, 2), "fee": fee}


def _sell(date, code="600001", qty=1000, price=10.0, fee=0.0, pnl=0.0):
    return {"date": date, "side": "SELL", "code": code, "qty": qty, "price": price,
            "amount": round(price * qty, 2), "fee": fee, "realized_pnl": pnl}


def test_exposure_from_equity_snapshots_when_they_cover_the_window(env):
    '有逐日快照就用**精确**口径(盯市 market_value/total), 且标 approximate=False'
    b = _exp_env(env, trades=[_buy("2026-07-01"), _sell("2026-07-03")],
                 cash=100_000.0, positions={},
                 snapshots=[{"date": "2026-07-01", "cash": 50_000, "mv": 50_000},
                            {"date": "2026-07-02", "cash": 0, "mv": 100_000},
                            {"date": "2026-07-03", "cash": 100_000, "mv": 0}])
    ex = b["exposure"]
    assert ex["method"] == "equity_snapshot"
    assert ex["approximate"] is False
    assert ex["snapshot_coverage"] == pytest.approx(1.0)
    assert ex["avg_exposure"] == pytest.approx((0.5 + 1.0 + 0.0) / 3, abs=1e-6)
    assert b["excess_status"] == "interpretable"


def test_exposure_falls_back_to_trade_replay_and_says_it_is_approximate(env):
    """没有足够快照 → 成交回放的**成本基**近似, 必须标近似 + 失效场景。"""
    b = _exp_env(env, trades=[_buy("2026-07-01", fee=5.0)],
                 cash=89_995.0, prices={"600001": 10.0},
                 positions={"600001": {"qty": 1000, "cost_amount": 10_005.0,
                                       "available_qty": 1000,
                                       "entry_date": "2026-07-01"}})
    ex = b["exposure"]
    assert ex["method"] == "trade_replay"
    assert ex["approximate"] is True, "近似值不标近似 = 又一个看着可信的假数"
    assert ex["snapshot_days"] == 0

    assert ex["avg_exposure"] == pytest.approx(0.10005, abs=1e-6)
    assert ex["days_in_market_pct"] == pytest.approx(1.0)

    assert "成本基" in ex["caveat"] and "高估" in ex["caveat"], ex["caveat"]


def test_low_exposure_excess_is_flagged_and_decomposed_into_cash_effect(env):
    '⭐核心用例: 复刻 m_intraday_v1'
    b = _exp_env(env, rets=_RETS_DOWN,
                 trades=[_buy("2026-07-01"), _sell("2026-07-02", price=15.9, pnl=5900.0)],
                 cash=105_900.0, positions={})
    mkt = _expected(_RETS_DOWN)
    assert b["model_return"] == pytest.approx(0.059, abs=1e-6)
    assert b["market_return"] == pytest.approx(mkt, abs=1e-6)
    ex = b["exposure"]

    assert ex["avg_exposure"] == pytest.approx(0.1 / 3, abs=1e-6)
    assert b["excess_status"] == "low_exposure", "低暴露没被标出来, excess 会被当成结论"

    assert b["cash_effect"] + b["exposure_adjusted_excess"] == pytest.approx(
        b["excess"], abs=1e-6)

    assert b["exposure_adjusted_excess"] == pytest.approx(
        0.059 - (0.1 / 3) * mkt, abs=1e-6)

    assert b["cash_effect"] > b["exposure_adjusted_excess"]

    b2 = _exp_env(env, rets=_RETS_DOWN, mid="m_exp_full",
                  trades=[_buy("2026-07-01", qty=9000, price=10.0)],
                  cash=10_000.0, prices={"600001": 10.655},
                  positions={"600001": {"qty": 9000, "cost_amount": 90_000.0,
                                        "available_qty": 9000,
                                        "entry_date": "2026-07-01"}})
    assert b2["exposure"]["avg_exposure"] > 0.5
    assert b2["excess_status"] == "interpretable"


def test_exposure_unknown_is_said_out_loud_not_defaulted_to_zero(env):
    '算不出来就报算不出来'
    b = _exp_env(env, trades=[_buy("2026-07-01")], cash=100_000.0, positions={})
    ex = b["exposure"]
    assert ex["method"] == "unavailable"
    assert ex["avg_exposure"] is None, "算不出来却给了个数"
    assert ex["reason"], "给了 null 却不说为什么"
    assert b["excess_status"] == "exposure_unknown"

    assert b["exposure_adjusted_excess"] is None and b["cash_effect"] is None

    assert b["available"] is True and b["excess"] is not None


def test_excess_status_legend_and_caliber_state_the_reading_rule(env):
    """三态要有释义(顶层一份), 口径说明要写清"低暴露看绝对收益不看 excess"这条规则。"""
    b = _exp_env(env, rets=_RETS_DOWN,
                 trades=[_buy("2026-07-01"), _sell("2026-07-02", price=15.9, pnl=5900.0)],
                 cash=105_900.0, positions={})
    res = _call(env)
    legend = res["excess_status_legend"]
    assert b["excess_status"] in legend
    assert {r["benchmark"]["excess_status"] for r in res["models"]} <= set(legend)
    assert "绝对收益" in legend["low_exposure"], legend["low_exposure"]
    assert "不可解读" in legend["exposure_unknown"]
    cal = res["benchmark_caliber"]
    assert "低暴露" in cal and "绝对收益" in cal, cal


def _make_nn(dd, mid, digest=""):
    """一个 bar级NN 模型(required_artifacts 非空), 可选声明产物 digest。"""
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    m = QuantModel(id=mid, name=mid, source="test",
                   genome=Genome(strategy_id="bar_nn_portfolio", params={},
                                 max_positions=5, max_exposure_pct=0.8),
                   metrics=ModelMetrics(sharpe=1.0, n_trials=1),
                   status="running", listed=True, initial_capital=100_000.0)
    if digest:
        m.artifact_digests = {"bar_nn_weights.npz": digest}
    return ModelStore(str(dd)).save(m)


def test_artifacts_reports_each_models_own_digest(env):
    from app.services import artifact_store
    raw = b"weights-v2"
    sha = artifact_store.put(env.dd, raw)
    _make_nn(env.dd, "m_nn_cas", digest=sha)

    arts = _call(env)["artifacts"]
    entry = arts["by_model"]["m_nn_cas"][0]
    assert entry["name"] == "bar_nn_weights.npz"
    assert entry["sha256"] == sha and entry["source"] == "store"
    assert entry["found"] is True and entry["bytes"] == len(raw)
    assert arts["migration"]["complete"] is True
    assert arts["migration"]["on_legacy_fallback"] == 0
    assert arts["store"]["count"] == 1 and arts["store"]["referenced"] == 1


def test_artifacts_keeps_legacy_file_as_a_separate_labelled_section(env):
    """遗留全局文件那段保留, 但**独立成段**并标注它是未迁移模型的回落路径。"""
    import hashlib
    raw = b"legacy-weights"
    (env.dd / "bar_nn_weights.npz").write_bytes(raw)
    _make_nn(env.dd, "m_nn_old")

    arts = _call(env)["artifacts"]
    lg = arts["legacy_global_file"]["bar_nn_weights.npz"]
    assert lg["exists"] is True and lg["bytes"] == len(raw)
    assert lg["sha256"] == hashlib.sha256(raw).hexdigest()
    assert lg["mtime"] > 0 and lg["mtime_cn"].startswith("20")
    assert "尚未绑定 digest" in arts["legacy_note"], arts.get("legacy_note")

    assert "bar_nn_weights.npz" not in arts
    assert arts["by_model"]["m_nn_old"][0]["source"] == "legacy"
    assert arts["migration"]["on_legacy_fallback"] == 1
    assert arts["migration"]["complete"] is False, "还有模型没迁, 不能报完成"


def test_artifacts_declared_digest_missing_from_store_is_loud(env):
    """声明了 digest 但库里没有 ⇒ 该模型**跑不起来**, 必须报出来而不是显示成正常。"""
    _make_nn(env.dd, "m_nn_lost", digest="a" * 64)
    e = _call(env)["artifacts"]["by_model"]["m_nn_lost"][0]
    assert e["found"] is False and e["source"] == "store"
    assert "无法运行" in str(e.get("note", ""))


def test_artifacts_absent_for_models_without_external_deps(env):
    """进化/GBDT 模型没有外部产物 —— 不该在 by_model 里造一条空记录。"""
    _make_model(env.dd, mid="m_plain")
    arts = _call(env)["artifacts"]
    assert "m_plain" not in arts["by_model"]
    assert arts["migration"]["models_needing_artifacts"] == 0
    assert arts["migration"]["complete"] is True


def _gc(env, **params):
    return env.client.post("/api/remote/task",
                           json={"task": "artifact_gc", **params},
                           headers={"X-API-Key": _KEY})


def test_artifact_gc_lists_orphans_and_never_deletes(env):
    from app.services import artifact_store
    ref = artifact_store.put(env.dd, b"referenced-weights")
    orphan = artifact_store.put(env.dd, b"orphan-weights")
    _make_nn(env.dd, "m_nn_ref", digest=ref)

    r = _gc(env)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["dry_run"] is True
    assert [x["sha256"] for x in d["unreferenced"]] == [orphan]
    assert d["unreferenced"][0]["bytes"] == len(b"orphan-weights")
    assert d["unreferenced"][0]["mtime"] > 0
    assert d["total"] == 2 and d["referenced"] == 1

    assert artifact_store.exists(env.dd, orphan) and artifact_store.exists(env.dd, ref)


def test_artifact_gc_refuses_to_actually_delete(env):
    """传 dry_run=false 必须被**拒绝**并说明理由, 不能默默删。"""
    from app.services import artifact_store
    orphan = artifact_store.put(env.dd, b"orphan-weights")
    r = _gc(env, dry_run=False)
    assert r.status_code == 400, r.text

    assert "只列不删" in json.dumps(r.json(), ensure_ascii=False), r.text
    assert artifact_store.exists(env.dd, orphan), "产物被删了"
