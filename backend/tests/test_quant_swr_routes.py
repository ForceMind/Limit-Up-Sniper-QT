from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import duckdb
import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.services import quant_swr as q
from app.services import rotation

CANON = ["/api/quant/rotation", "/api/quant/sectors?kind=industry", "/api/quant/sectors?kind=concept",
         "/api/quant/breadth?days=60", "/api/quant/divergence?days=5", "/api/quant/lhb",
         "/api/quant/hot_stocks?days=3"]
KEYS = ["rotation", "sectors:industry", "sectors:concept", "breadth", "divergence", "lhb", "hot_stocks"]
N = 30


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


class Repo:
    def __init__(self, data_dir):
        self.store = SimpleNamespace(data_dir=data_dir)
        self.con = duckdb.connect()
        rng = np.random.default_rng(3)
        days, d = [], date(2026, 9, 1)
        while len(days) < 15:
            if d.weekday() < 5:
                days.append(d)
            d += timedelta(days=1)
        rows = []
        for i in range(N):
            px = 10 + i * 0.5
            for dt in days:
                px *= 1 + rng.normal(0, 0.03)
                rows.append((f"{600000 + i:06d}", dt, round(px, 4), round(float(rng.uniform(1e7, 1e9)), 2)))
        df = pl.DataFrame(rows, schema=["symbol", "date", "close", "amount"], orient="row")
        self.con.register("k0", df.to_arrow())
        self.con.execute("CREATE TABLE kline_daily AS SELECT * FROM k0")
        self.calls = 0
        self.fail = False
        self._lock = threading.Lock()

    def add_day(self, factor=1.05):
        nxt = self.con.execute("SELECT max(date) + 1 FROM kline_daily").fetchone()[0]
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        self.con.execute("INSERT INTO kline_daily SELECT symbol, ?, close * ?, amount FROM kline_daily "
                         "WHERE date = (SELECT max(date) FROM kline_daily)", [nxt, factor])

    def execute_all(self, sql, params=None):
        with self._lock:
            self.calls += 1
        if self.fail:
            raise RuntimeError("查询失败 xyz")
        return self.con.execute(sql, params or []).fetchall()


def _write_tables(data_dir):
    codes = [f"{600000 + i:06d}" for i in range(N)]
    rng = np.random.default_rng(5)
    for folder, col, vals in (
        ("ext_hy_ths", "所属行业", [f"行业{i % 3}" for i in range(N)]),
        ("ext_gn_ths", "概念", [";".join(f"概念{j}" for j in rng.choice(8, 2, replace=False)) for _ in range(N)]),
    ):
        (data_dir / "ext_data" / folder).mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"code": codes, col: vals}).write_parquet(data_dir / "ext_data" / folder / "p.parquet")
    (data_dir / "lhb").mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": ["600001", "600002", "600003"], "name": ["甲", "乙", "丙"],
                  "date": ["2026-09-15"] * 3, "net_amount": [3.0, 2.0, 1.0],
                  "buy_amount": [5.0, 4.0, 3.0], "sell_amount": [2.0, 2.0, 2.0]}
                 ).write_parquet(data_dir / "lhb" / "lhb.parquet")


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    from app.api import lhb, news
    from app.services import divergence, market_breadth
    q.clear()
    monkeypatch.delenv("QUANT_SWR", raising=False)
    monkeypatch.setattr(rotation, "_latest_entry", None)
    monkeypatch.setattr(rotation, "_sector_cache", {})
    monkeypatch.setitem(rotation._industry_cache, "data", None)
    monkeypatch.setattr(market_breadth, "_cache", {})
    monkeypatch.setitem(divergence._cache, "data", None)
    monkeypatch.setitem(lhb._read_cache, "data", None)
    monkeypatch.setitem(news._hot_stocks_cache, "data", None)
    yield
    q.clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.api import news
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    from app.main import app
    from app.services import auth as auth_service
    repo = Repo(tmp_path)
    app.state.repo = repo
    auth_service.set_password("admin-pw-123456")
    _write_tables(tmp_path)
    today = date.today().isoformat() + " 10:00:00"
    ai = SimpleNamespace(df=pl.DataFrame({"news_id": ["n1", "n2"], "codes": ["600001,600002", "600001"],
                                          "names": ["甲,乙", "甲"], "sentiment": ["利好", "利空"]}))
    monkeypatch.setattr(news, "_load_analysis", lambda dd: ai.df)
    monkeypatch.setattr(news, "load_news", lambda dd: pl.DataFrame({"id": ["n1", "n2"], "time": [today, today]}))
    clock = Clock()
    monkeypatch.setattr(q, "_now", clock)
    return SimpleNamespace(client=TestClient(app), repo=repo, clock=clock, dir=tmp_path, app=app, ai=ai)


def _age_latest_pct(seconds):
    """让 rotation._latest_pct_rows 的内部缓存"变老"(真实时间不会在测试里流逝)。"""
    e = rotation._latest_entry
    if e is not None:
        rotation._latest_entry = (e[0], e[1], e[2] - seconds, e[3])


def _count_latest_sql(env, delay=0.0):
    box = {"n": 0}
    orig = env.repo.execute_all

    def wrapped(sql, params=None):
        if sql == rotation._LATEST_PCT_SQL:
            box["n"] += 1
            if delay:
                time.sleep(delay)
        return orig(sql, params)
    env.repo.execute_all = wrapped
    return box


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


def test_canonical_requests_are_served_from_swr_with_age_header(env):
    for url in CANON:
        r = env.client.get(url)
        assert r.status_code == 200, (url, r.text[:200])
        assert r.headers["x-cache-age"] == "0", url
    assert sorted(q._entries) == sorted(KEYS)
    calls = env.repo.calls
    env.clock.t += 100
    for url in CANON:
        r = env.client.get(url)
        assert r.headers["x-cache-age"] == "100", url
    assert env.repo.calls == calls


KEY_URL = dict(zip(KEYS, CANON))


def _mutate(env, key):
    """让 key 对应的底层数据变一下(接口内部各自还有 300s/60s 缓存, 真实时间没过期)。"""
    if key == "lhb":
        pl.DataFrame({"symbol": ["600009"], "name": ["新"], "date": ["2026-09-16"], "net_amount": [9.0],
                      "buy_amount": [9.0], "sell_amount": [0.0]}).write_parquet(env.dir / "lhb" / "lhb.parquet")
    elif key == "hot_stocks":
        env.ai.df = pl.DataFrame({"news_id": ["n1"], "codes": ["600003"], "names": ["丙"], "sentiment": ["利好"]})
    else:
        env.repo.add_day(0.5 if key == "divergence" else 1.08)
        _age_latest_pct(100)


@pytest.mark.parametrize("key", KEYS)
def test_expired_serves_stale_then_background_refresh_picks_up_new_data(env, key):
    """过期后立即拿旧值; 后台刷新必须绕过接口内部缓存(force), 否则两层叠加拿到的还是旧数据。"""
    url = KEY_URL[key]
    r1 = env.client.get(url).json()
    _mutate(env, key)
    env.clock.t += 400
    r2 = env.client.get(url)
    assert r2.json() == r1 and int(r2.headers["x-cache-age"]) >= 400
    assert _wait(lambda: not q._refreshing)
    r3 = env.client.get(url).json()
    assert r3 != r1, key
    if key == "breadth":
        assert r3["regime"]["latest"]["date"] == r3["series"][-1]["date"]


def test_expired_refresh_picks_up_new_sector_tables(env):
    """行业/概念表变了: 后台刷新必须把 force 一路透传到 _industry_map/_sector_map, 不能拿它们 300s 缓存里的旧映射。"""
    rot0 = env.client.get("/api/quant/rotation").json()
    ind0 = env.client.get("/api/quant/sectors?kind=industry").json()
    con0 = env.client.get("/api/quant/sectors?kind=concept").json()
    assert rot0["industries"] == 3
    codes = [f"{600000 + i:06d}" for i in range(N)]
    pl.DataFrame({"code": codes, "所属行业": [f"新行业{i % 2}" for i in range(N)]}).write_parquet(
        env.dir / "ext_data" / "ext_hy_ths" / "p.parquet")
    pl.DataFrame({"code": codes, "概念": [f"新概念{i % 4}" for i in range(N)]}).write_parquet(
        env.dir / "ext_data" / "ext_gn_ths" / "p.parquet")
    env.clock.t += 400
    for u in ("/api/quant/rotation", "/api/quant/sectors?kind=industry", "/api/quant/sectors?kind=concept"):
        env.client.get(u)
    assert _wait(lambda: not q._refreshing)
    rot1 = env.client.get("/api/quant/rotation").json()
    ind1 = env.client.get("/api/quant/sectors?kind=industry").json()
    con1 = env.client.get("/api/quant/sectors?kind=concept").json()
    names = lambda r: {x["sector"] for x in r["top"] + r["bottom"]}      # noqa: E731
    assert rot1["industries"] == 2
    assert names(ind0) == {"行业0", "行业1", "行业2"} and names(ind1) == {"新行业0", "新行业1"}
    assert names(con0) != names(con1) and names(con1) <= {f"新概念{i}" for i in range(4)}


@pytest.mark.parametrize("url", ["/api/quant/breadth?days=30", "/api/quant/divergence?days=7",
                                 "/api/quant/hot_stocks?days=5", "/api/quant/sectors?kind=zzz",
                                 "/api/quant/lhb?limit=10", "/api/quant/lhb?search=甲"])
def test_non_canonical_params_bypass_swr(env, url):
    r = env.client.get(url)
    assert r.status_code == 200
    assert "x-cache-age" not in r.headers
    assert q._entries == {}


def test_switch_off_falls_back_to_original_path_with_identical_bodies(env, monkeypatch):
    monkeypatch.setenv("QUANT_SWR", "0")
    off = {u: env.client.get(u) for u in CANON}
    assert all("x-cache-age" not in r.headers for r in off.values()) and q._entries == {}
    monkeypatch.delenv("QUANT_SWR")
    _clear_internal_caches(monkeypatch)
    on = {u: env.client.get(u) for u in CANON}
    assert all("x-cache-age" in r.headers for r in on.values())
    for u in CANON:
        assert on[u].json() == off[u].json(), u


def _clear_internal_caches(monkeypatch):
    from app.api import lhb, news
    from app.services import divergence, market_breadth
    monkeypatch.setattr(rotation, "_latest_entry", None)
    monkeypatch.setattr(rotation, "_sector_cache", {})
    monkeypatch.setitem(rotation._industry_cache, "data", None)
    monkeypatch.setattr(market_breadth, "_cache", {})
    monkeypatch.setitem(divergence._cache, "data", None)
    monkeypatch.setitem(lhb._read_cache, "data", None)
    monkeypatch.setitem(news._hot_stocks_cache, "data", None)


def test_breadth_query_failure_is_not_cached_and_recovers(env):
    """market_breadth 查询失败会吞成 []: 不能被 SWR 当成功值缓存, 恢复后立刻拿到真数据。"""
    env.repo.fail = True
    r = env.client.get("/api/quant/breadth?days=60")
    assert r.status_code == 200 and r.json()["series"] == []
    assert "breadth" not in q._entries
    env.repo.fail = False
    assert env.client.get("/api/quant/breadth?days=60").json()["series"]


def test_refresh_failure_does_not_replace_good_breadth_with_empty(env):
    good = env.client.get("/api/quant/breadth?days=60").json()
    assert good["series"]
    env.repo.fail = True
    env.clock.t += 400
    r = env.client.get("/api/quant/breadth?days=60")
    assert r.json() == good
    assert _wait(lambda: not q._refreshing)
    assert q._entries["breadth"][1] == good
    assert env.client.get("/api/quant/breadth?days=60").json() == good


def test_empty_results_are_not_cached(env, monkeypatch):
    env.ai.df = pl.DataFrame({"news_id": [], "codes": [], "names": [], "sentiment": []},
                             schema={"news_id": pl.Utf8, "codes": pl.Utf8, "names": pl.Utf8, "sentiment": pl.Utf8})
    assert env.client.get("/api/quant/hot_stocks?days=3").json() == {"items": [], "days": 3}
    assert "hot_stocks" not in q._entries
    (env.dir / "lhb" / "lhb.parquet").unlink()
    assert env.client.get("/api/quant/lhb").json()["items"] == []
    assert "lhb" not in q._entries


def test_unavailable_results_are_not_cached(env):
    (env.dir / "ext_data" / "ext_hy_ths" / "p.parquet").unlink()
    assert env.client.get("/api/quant/rotation").json()["available"] is False
    assert env.client.get("/api/quant/sectors?kind=industry").json()["available"] is False
    assert "rotation" not in q._entries and "sectors:industry" not in q._entries
    assert env.client.get("/api/quant/sectors?kind=concept").json()["available"] is True
    assert "sectors:concept" in q._entries
    env.repo.con.execute("DELETE FROM kline_daily")
    assert env.client.get("/api/quant/divergence?days=5").json()["median_ret"] is None
    assert "divergence" not in q._entries


def test_divergence_failure_still_503_and_not_cached(env):
    env.repo.fail = True
    r = env.client.get("/api/quant/divergence?days=5")
    assert r.status_code == 503 and r.json()["detail"] == "资金背离查询失败, 请稍后重试"
    assert "divergence" not in q._entries


def test_warm_quant_fills_every_key_then_first_requests_all_hit(env):
    from app.api.user_bff.market import warm_quant
    warm_quant(env.app)
    assert sorted(q._entries) == sorted(KEYS)
    calls = env.repo.calls
    for url in CANON:
        r = env.client.get(url)
        assert r.status_code == 200 and "x-cache-age" in r.headers
    assert env.repo.calls == calls


def test_warm_quant_one_failure_does_not_block_others(env, monkeypatch):
    from app.api.user_bff import market
    monkeypatch.setitem(market._QUANT_SPECS, "breadth",
                        (300.0, lambda repo, dd, force: (_ for _ in ()).throw(RuntimeError("x"))))
    market.warm_quant(env.app)
    assert "breadth" not in q._entries and len(q._entries) == len(KEYS) - 1


def test_start_quant_prewarm_waits_for_snapshot_prewarm_event(env):
    from app.api.user_bff.market import start_quant_prewarm
    gate = threading.Event()
    start_quant_prewarm(env.app, gate)
    time.sleep(0.15)
    assert q._entries == {}
    gate.set()
    assert _wait(lambda: len(q._entries) == len(KEYS))


def test_concurrent_first_screen_after_prewarm_has_no_errors(env):
    from app.api.user_bff.market import warm_quant
    warm_quant(env.app)
    codes = []
    barrier = threading.Barrier(len(CANON))

    def hit(url):
        barrier.wait()
        codes.append(env.client.get(url).status_code)
    ts = [threading.Thread(target=hit, args=(u,)) for u in CANON]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert codes == [200] * len(CANON)


def test_main_wires_quant_prewarm_behind_api_role_and_switch():
    """弱断言(只查接线, 不是行为): main.py 在 role.is_api() 块里调用 start_quant_prewarm, 且受开关控制。"""
    import inspect

    import app.main as m
    src = inspect.getsource(m)
    i = src.index("start_quant_prewarm")
    head = src[max(0, i - 1500):i]
    assert "if role.is_api():" in head and "quant_swr.enabled()" in head and "_snap_done" in src[i:i + 200]


def test_sector_map_slots_by_normalized_kind(env, monkeypatch):
    reads = [0]
    orig = pl.read_parquet

    def counting(*a, **k):
        reads[0] += 1
        return orig(*a, **k)
    monkeypatch.setattr(pl, "read_parquet", counting)
    for _ in range(3):
        rotation._sector_map(env.dir, "industry")
        rotation._sector_map(env.dir, "concept")
    assert reads[0] == 2
    reads[0] = 0
    for k in ("x1", "x2", "x3"):
        rotation._sector_map(env.dir, k)
    assert reads[0] == 0


def test_force_bypasses_latest_pct_and_industry_and_sector_caches(env):
    repo, d = env.repo, env.dir
    a = rotation._latest_pct_rows(repo, d)
    i0 = rotation._industry_map(d)
    s0 = rotation._sector_map(d, "industry")
    repo.add_day(1.1)
    pl.DataFrame({"code": ["600001"], "所属行业": ["新行业"]}).write_parquet(
        d / "ext_data" / "ext_hy_ths" / "p.parquet")
    assert rotation._latest_pct_rows(repo, d) is a
    assert rotation._latest_pct_rows(repo, d, force=True) is a
    _age_latest_pct(10)
    assert rotation._latest_pct_rows(repo, d) is a
    assert rotation._latest_pct_rows(repo, d, force=True) != a
    assert rotation._industry_map(d) is i0
    assert rotation._industry_map(d, force=True)["industry"].to_list() == ["新行业"]
    assert rotation._sector_map(d, "industry") is s0
    assert rotation._sector_map(d, "industry", force=True)["sector"].to_list() == ["新行业"]


def test_force_bypasses_breadth_divergence_lhb_and_hot_stocks_caches(env):
    from app.api import lhb, news
    from app.services.divergence import divergence_ranking
    from app.services.market_breadth import market_breadth, market_regime

    b0 = market_breadth(env.repo, 60)
    env.repo.add_day(1.1)
    assert market_breadth(env.repo, 60) is b0
    assert market_breadth(env.repo, 60, force=True)[-1]["date"] != b0[-1]["date"]
    r0 = market_regime(env.repo)
    env.repo.add_day(1.1)
    assert market_regime(env.repo) == r0
    assert market_regime(env.repo, force=True)["latest"]["date"] != r0["latest"]["date"]

    d0 = divergence_ranking(env.repo, 5)
    env.repo.add_day(0.5)
    assert divergence_ranking(env.repo, 5) is d0
    assert divergence_ranking(env.repo, 5, force=True) is not d0

    l0 = lhb.lhb_items(env.dir, 60, 0, "", "")
    pl.DataFrame({"symbol": ["600009"], "name": ["新"], "date": ["2026-09-16"], "net_amount": [9.0],
                  "buy_amount": [9.0], "sell_amount": [0.0]}).write_parquet(env.dir / "lhb" / "lhb.parquet")
    assert lhb.lhb_items(env.dir, 60, 0, "", "") == l0
    assert lhb.lhb_items(env.dir, 60, 0, "", "", force=True)["items"][0]["symbol"] == "600009"

    h0 = news.hot_stocks_data(env.dir, 3, 15)
    env.ai.df = pl.DataFrame({"news_id": ["n1"], "codes": ["600003"], "names": ["丙"], "sentiment": ["利好"]})
    assert news.hot_stocks_data(env.dir, 3, 15) is h0
    assert news.hot_stocks_data(env.dir, 3, 15, force=True)["items"][0]["code"] == "600003"


def test_empty_hot_stocks_is_not_recomputed_on_every_request(env, monkeypatch):
    """新闻空窗(长假/AI 停摆): 空结果不进 SWR, 但冷路径不 force, 接口内部 60s 空缓存照常挡住重复读全量新闻。"""
    from app.api import news
    calls = [0]

    def counting(dd):
        calls[0] += 1
        return pl.DataFrame({"news_id": [], "codes": [], "names": [], "sentiment": []},
                            schema={"news_id": pl.Utf8, "codes": pl.Utf8, "names": pl.Utf8, "sentiment": pl.Utf8})
    monkeypatch.setattr(news, "_load_analysis", counting)
    for _ in range(3):
        assert env.client.get("/api/quant/hot_stocks?days=3").json() == {"items": [], "days": 3}
    assert calls[0] == 1 and "hot_stocks" not in q._entries


def test_concurrent_cold_start_shares_one_latest_pct_query(env):
    """缓存全空时首屏并发请求 rotation + sectors×2: 共享的全表窗口 SQL 只跑一次(force 不能破坏单飞)。"""
    box = _count_latest_sql(env, delay=0.2)
    urls = ["/api/quant/rotation", "/api/quant/sectors?kind=industry", "/api/quant/sectors?kind=concept"]
    barrier, codes = threading.Barrier(3), []

    def hit(u):
        barrier.wait()
        codes.append(env.client.get(u).status_code)
    ts = [threading.Thread(target=hit, args=(u,)) for u in urls]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert codes == [200] * 3 and box["n"] == 1


def test_prewarm_and_batch_refresh_each_run_the_latest_pct_query_once(env):
    from app.api.user_bff.market import warm_quant
    box = _count_latest_sql(env)
    warm_quant(env.app)
    assert box["n"] == 1
    _age_latest_pct(100)
    env.clock.t += 400
    for u in ("/api/quant/rotation", "/api/quant/sectors?kind=industry", "/api/quant/sectors?kind=concept"):
        env.client.get(u)
    assert _wait(lambda: not q._refreshing)
    assert box["n"] == 2


def test_warm_quant_only_recomputes_expired_keys(env):
    from app.api.user_bff.market import warm_quant
    assert warm_quant(env.app) == len(KEYS)
    assert warm_quant(env.app) == 0
    env.clock.t += 100
    assert warm_quant(env.app) == 1
    env.clock.t += 400
    assert warm_quant(env.app) == len(KEYS)


def test_start_quant_prewarm_starts_heartbeat_after_warm(env, monkeypatch):
    from app.api.user_bff import market
    beats = []
    monkeypatch.setattr(q, "run_heartbeat", lambda warm: beats.append(warm()))
    market.start_quant_prewarm(env.app, None)
    assert _wait(lambda: beats)
    assert beats == [0]
    assert len(q._entries) == len(KEYS)


def test_start_quant_prewarm_skips_heartbeat_when_disabled(env, monkeypatch):
    from app.api.user_bff import market
    beats = []
    monkeypatch.setenv("QUANT_SWR_HEARTBEAT", "0")
    monkeypatch.setattr(q, "run_heartbeat", lambda warm: beats.append(1))
    market.start_quant_prewarm(env.app, None)
    assert _wait(lambda: len(q._entries) == len(KEYS))
    time.sleep(0.2)
    assert beats == []
