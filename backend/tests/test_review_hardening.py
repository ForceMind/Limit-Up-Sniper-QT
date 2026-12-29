from __future__ import annotations

import types

import polars as pl

from app.services.stock_names import resolve_stock_names


class _FakeDB:
    def execute(self, _sql, params=None):
        rows = [("600487", "亨通光电")]
        wanted = set(params or [])

        class _R:
            def fetchall(self):
                return [(s, n) for s, n in rows if s in wanted]
        return _R()


def test_resolve_names_includes_raw_suffix_alias():
    repo = types.SimpleNamespace(db=_FakeDB(),
                             execute_all=lambda sql, params=None: _FakeDB().execute(sql, params).fetchall())
    out = resolve_stock_names(repo, ["600487.SH"])
    assert out["600487"] == "亨通光电"
    assert out["600487.SH"] == "亨通光电"


def test_compact_keeps_parts_when_one_is_corrupt(tmp_path):
    from app.services.kline_sync import _compact_minute_partitions
    day = tmp_path / "kline_minute" / "date=2026-07-10"
    day.mkdir(parents=True)
    good = pl.DataFrame({"symbol": ["A"], "datetime": [1], "close": [1.0]})
    good.write_parquet(day / "part-a-0.parquet")
    (day / "part-b-1.parquet").write_bytes(b"NOT A PARQUET FILE")
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    _compact_minute_partitions(repo)
    left = sorted(p.name for p in day.glob("*.parquet"))
    assert left == ["part-a-0.parquet", "part-b-1.parquet"]


def test_compact_merges_when_all_parts_healthy(tmp_path):
    from app.services.kline_sync import _compact_minute_partitions
    day = tmp_path / "kline_minute" / "date=2026-07-11"
    day.mkdir(parents=True)
    pl.DataFrame({"symbol": ["A"], "datetime": [1], "close": [1.0]}).write_parquet(day / "part-a-0.parquet")
    pl.DataFrame({"symbol": ["B"], "datetime": [2], "close": [2.0]}).write_parquet(day / "part-b-1.parquet")
    repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    _compact_minute_partitions(repo)
    left = sorted(p.name for p in day.glob("*.parquet"))
    assert left == ["part.parquet"]
    assert pl.read_parquet(day / "part.parquet").height == 2


def test_admin_account_requires_session(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import auth as auth_api

    app = FastAPI()
    app.include_router(auth_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    called = {"verify": 0}

    def _fake_verify(_pw):
        called["verify"] += 1
        return True

    monkeypatch.setattr(auth_api.auth, "verify_and_create_session", _fake_verify)
    c = TestClient(app)
    r = c.post("/api/auth/admin-account",
               json={"username": "admin2", "current_password": "guess123"})
    assert r.status_code == 401
    assert called["verify"] == 0


def test_admin_account_wrong_password_hits_rate_limit(tmp_path, monkeypatch):
    """P2(三轮): 有会话但连续错密码 → 计入失败限流, 达阈值返回 429(此前永不触发)。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import auth as auth_api

    app = FastAPI()
    app.include_router(auth_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(auth_api.auth, "is_valid_session", lambda _t: True)
    monkeypatch.setattr(auth_api.auth, "verify_password", lambda _p: False)

    monkeypatch.setattr(auth_api, "_fail_counter", {})
    c = TestClient(app)
    c.cookies.set(auth_api.COOKIE_NAME, "tok")
    codes = []
    for _ in range(auth_api._MAX_FAILS + 2):
        r = c.post("/api/auth/admin-account",
                   json={"username": "admin2", "current_password": "wrong"})
        codes.append(r.status_code)
    assert 429 in codes
    assert codes[0] == 401


def test_stock_reports_concurrent_saves_all_persist(tmp_path, monkeypatch):
    """五轮P1-2: 并发保存报告不再互相覆盖(此前40并发只活1条)。"""
    import threading as th

    from app.services import stock_reports as sr
    monkeypatch.setattr(sr, "_path", lambda: tmp_path / "reports.json")
    n = 20
    threads = [th.Thread(target=sr.save_report,
                         args=({"symbol": f"60000{i%10}", "content": f"r{i}"},))
               for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(sr.list_reports()) == n


def test_maintenance_mode_blocks_new_tasks(tmp_path):
    """五轮P1-4: 维护模式内 create 一律拒绝; 有活跃任务时进不了维护; 退出后恢复。"""
    import pytest

    from app.services.pipeline_jobs import JobStore
    js = JobStore(store_dir=tmp_path / "jobs")

    jid, _ = js.create()
    with pytest.raises(RuntimeError):
        with js.maintenance():
            pass
    js.start(jid)
    js.succeed(jid, {})

    with js.maintenance():
        with pytest.raises(RuntimeError):
            js.create()

    jid2, _ = js.create()
    assert jid2


def test_top_rows_drops_corrupt_realtime_rows():
    """涨跌榜过滤合成行情中的非法代码和越界主板涨跌幅。"""
    from app.services.market_overview_builder import _top_rows
    rows = [
        {"symbol": "001801.SZ", "name": "示例甲", "change_pct": 0.09, "amount": 1e8, "turnover_rate": 5.0},
        {"symbol": "006610.SZ", "name": "", "change_pct": 0.04, "amount": 2e4},
        {"symbol": "IDX.HS300", "name": "", "change_pct": 0.02, "amount": 1e9},
        {"symbol": "001802.SZ", "name": "示例乙", "change_pct": -1.0, "amount": 1e8},
        {"symbol": "600803.SH", "name": "示例丙", "change_pct": -0.03, "amount": 3e8, "turnover_rate": 1.2},
    ]

    rows.append({"symbol": "001804.SZ", "name": "示例丁", "change_pct": 0.305, "amount": 1e8})
    rows.append({"symbol": "920805.BJ", "name": "示例戊", "change_pct": 0.298, "amount": 5e7})
    out = _top_rows(rows, "change_pct", True)
    syms = [r["symbol"] for r in out]
    assert "IDX.HS300" not in syms
    assert "001802.SZ" not in syms
    assert "001804.SZ" not in syms
    assert "920805.BJ" in syms
    assert syms[0] == "920805.BJ"


def test_market_lists_drops_rows_without_real_name(monkeypatch):
    """只保留能从测试维表解析名称的标的。"""
    from app.services import market_overview_builder as mob
    board = [
        {"symbol": "001806.SZ", "name": "", "change_pct": 0.08, "amount": 1e6, "turnover_rate": None},
        {"symbol": "000001.SZ", "name": "", "change_pct": 0.05, "amount": 3e8, "turnover_rate": 2.0},
        {"symbol": "600519.SH", "name": "", "change_pct": 0.03, "amount": 5e8, "turnover_rate": 1.0},
    ]

    def _fake_heal(repo, rows, code_key="code"):
        m = {"000001": "示例甲", "600519": "示例乙"}
        for r in rows:
            nm = m.get(str(r.get(code_key, "")).split(".")[0])
            if nm:
                r["name"] = nm
    monkeypatch.setattr("app.services.stock_names.heal_names", _fake_heal)

    from app.services.stock_names import heal_names
    lists = {"top_gainers": mob._top_rows(board, "change_pct", True, limit=20)}
    assert any(row["symbol"] == "001806.SZ" for row in lists["top_gainers"])
    for k, rows in list(lists.items()):
        heal_names(None, rows, code_key="symbol")
        lists[k] = [r for r in rows if str(r.get("name") or "").strip()][:8]
    syms = [r["symbol"] for r in lists["top_gainers"]]
    assert "001806.SZ" not in syms
    assert "600519.SH" in syms and "000001.SZ" in syms
