from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app
    app.state.repo = KlineRepository(DataStore(tmp_path))

    from app.services import auth as auth_service
    auth_service.set_password("admin-pw-123456")


    from app.api import auth as auth_api
    with auth_api._fail_lock:
        auth_api._fail_counter.clear()

    yield TestClient(app)


def _register(client, username="alice", password="secret123"):
    from app.api import auth as auth_api
    cap = client.get("/api/auth/captcha").json()
    ans, _exp = auth_api._captcha_store[cap["captcha_id"]]
    return client.post("/api/auth/register", json={
        "username": username, "password": password,
        "captcha_id": cap["captcha_id"], "captcha_answer": str(ans),
    })


@pytest.mark.parametrize("bad", [
    "not-a-date",
    "9999-01-01",
    "1970-01-01",
    "../../etc/passwd",
    "2026-08-07 or 1=1",
])
def test_bad_as_of_rejected_before_becoming_a_cache_key(bad):
    '非法 as_of 必须 400, 而不是"缓存未命中"→ 在请求路径里跑一次冷启动重算'
    from fastapi import HTTPException

    from app.api.compat import validate_snapshot_as_of
    with pytest.raises(HTTPException) as ei:
        validate_snapshot_as_of(bad)
    assert ei.value.status_code == 400


@pytest.mark.parametrize("bad", ["not-a-date", "9999-01-01", "1970-01-01"])
def test_bad_as_of_is_rejected_at_the_real_boundary(client, bad):
    '上一条只证明"校验函数会拒"; 这一条证明**边界真的调了它**'
    res = client.get(f"/api/front/public_snapshot?as_of={bad}")
    assert res.status_code == 400, f"非法 as_of 被放行进了缓存/重算路径: {res.status_code}"


def test_good_as_of_passes_and_is_normalized():
    from app.api.compat import validate_snapshot_as_of
    today = date.today()
    assert validate_snapshot_as_of("") == ""
    assert validate_snapshot_as_of(today.isoformat()) == today.isoformat()
    ok = (today - timedelta(days=30)).isoformat()
    assert validate_snapshot_as_of(ok) == ok

    assert validate_snapshot_as_of(ok.replace("-", "")) == ok


def test_cold_locks_registry_is_bounded():
    """`_COLD_LOCKS` 曾按 key 只增不减 —— 遍历 as_of 就能让它无上限膨胀。"""
    from app.services import front_snapshot as fs
    fs.clear()
    try:
        for i in range(fs._MAX_COLD_LOCKS * 3):
            fs.get_or_stale(f"k{i}", lambda: {"v": 1}, ttl=999.0)
        assert len(fs._COLD_LOCKS) <= fs._MAX_COLD_LOCKS, (
            f"冷启动锁注册表没有上限: {len(fs._COLD_LOCKS)} 把")
    finally:
        fs.clear()


def test_cold_compute_has_a_global_concurrency_cap():
    """不同 key 之间也要有闸: single-flight 只按 key 去重, 拦不住"每个 key 各来一个"。"""
    import threading

    from app.services import front_snapshot as fs
    fs.clear()
    monkey_wait = fs._COLD_WAIT
    fs._COLD_WAIT = 0.2
    started, release = threading.Semaphore(0), threading.Event()
    try:
        def slow():
            started.release()
            release.wait(5.0)
            return {"v": 1}

        holders = [threading.Thread(target=fs.get_or_stale, args=(f"slow{i}", slow),
                                    kwargs={"ttl": 999.0}, daemon=True)
                   for i in range(fs._MAX_COLD)]
        for t in holders:
            t.start()
        for _ in holders:
            assert started.acquire(timeout=5.0)

        with pytest.raises(fs.SnapshotBusy):
            fs.get_or_stale("slow-extra", slow, ttl=999.0)
    finally:
        release.set()
        for t in holders:
            t.join(timeout=5.0)
        fs._COLD_WAIT = monkey_wait
        fs.clear()


def test_session_endpoint_is_public_and_says_anonymous(client):
    """未登录必须拿到 200 + username="" 的**确定答复** —— 回 401 就跟网络故障分不开了。"""
    res = client.get("/api/front/session")
    assert res.status_code == 200
    assert res.json() == {"username": "", "authenticated": False}


def test_session_endpoint_reports_the_cookie_identity(client):
    _register(client, "alice", "secret123")
    body = client.get("/api/front/session").json()
    assert body == {"username": "alice", "authenticated": True}


def test_session_endpoint_follows_the_cookie_when_the_browser_switches_account(client):
    """错账户的根因回归: 浏览器换了账号登录, 服务端认的就是新账号。

    页面以这个答复为准就不会再出现"界面写着 A、请求带着 B 的 cookie"。
    """
    _register(client, "alice", "secret123")
    assert client.get("/api/front/session").json()["username"] == "alice"

    _register(client, "bob", "secret456")
    assert client.get("/api/front/session").json()["username"] == "bob"


def test_session_endpoint_leaks_no_account_data(client):
    """它只回调用方自己的用户名; 多回任何账户字段都会让公开端点变成泄露口。"""
    _register(client, "alice", "secret123")
    assert set(client.get("/api/front/session").json()) == {"username", "authenticated"}


def test_frontend_asks_the_server_who_i_am_before_loading(client):
    """前端侧棘轮: index.html 必须真的调这个端点并挂上跨标签监听。

    不锁死写法只锁"这件事有没有做" —— 漏掉任何一半, 错账户的洞就还在。
    """
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "user_frontend" / "index.html").read_text(encoding="utf-8")
    assert "/api/front/session" in html, "页面没有向服务端确认身份"
    assert "_syncIdentity" in html and "await this._syncIdentity()" in html
    assert "_watchIdentityAcrossTabs" in html and "'storage'" in html, "没有跨标签同步"


def _daily_model(mid="m_daily_1", sizing="equal"):
    from app.services.quant_models import Genome, QuantModel
    return QuantModel(id=mid, name="日线策略模型", source="test",
                      genome=Genome(strategy_id="momentum_breakout", position_sizing=sizing))


def test_daily_model_is_not_listable_until_execution_policy_lands():
    from app.services.quant_models import DAILY_STRATEGY_LIVE_READY, listable_error
    assert DAILY_STRATEGY_LIVE_READY is False, "开关翻了就该同时删掉/改写本用例"
    err = listable_error(_daily_model())
    assert err and "日线" in err, "日线模型仍能上架 —— 硬闸没生效"


def test_daily_gate_preserves_intraday_and_external_model_routes():
    """盘中和外部调仓模型可通过日线执行配置校验。"""
    from app.services.quant_models import (
        EXTERNAL_REBALANCE_ENGINE,
        Genome,
        QuantModel,
        listable_error,
    )
    intraday = QuantModel(id="m_intraday", name="盘中", source="test",
                          genome=Genome(strategy_id="intraday_news"))
    ext = QuantModel(id="m_ext", name="外部调仓", source="test",
                     genome=Genome(strategy_id="bar_nn",
                                   params={"engine": EXTERNAL_REBALANCE_ENGINE}))
    for m in (intraday, ext):
        assert listable_error(m) == "", f"{m.id} 被误拦: {listable_error(m)}"


def test_daily_model_cannot_be_switched_to_running_via_api(client, tmp_path):
    """真走 API 而不是只调函数 —— 上架闸得长在边界上才算数。"""
    from app.services.quant_models import ModelStore
    store = ModelStore(str(tmp_path))
    m = _daily_model("m_daily_api")
    store.save(m)
    from app.services import auth as auth_service
    tok = auth_service.verify_and_create_session("admin-pw-123456", username="admin")
    client.cookies.set("tf_session", tok)
    res = client.post(f"/api/models/{m.id}/status", json={"status": "running"})
    assert res.status_code >= 400, f"日线模型被放进试运行态: {res.status_code} {res.text[:200]}"


def test_daily_model_import_is_demoted_not_published():
    """导入/恢复备份不该整条丢弃, 但也绝不能把日线模型直接恢复成上架态。"""
    from app.services.quant_models import demote_if_not_listable
    m = _daily_model("m_daily_import")
    m.listed = True
    m.status = "active"
    err = demote_if_not_listable(m)
    assert err, "导入闸没拦住"
    assert m.listed is False and m.status == "candidate"


def test_second_slot_still_gets_filled_after_the_first_buy_eats_the_fees(tmp_path):

    from app.services.paper_account import PaperAccount
    acct = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="m_two_slots")
    filled = []
    cash_budget_pct, max_positions = 1.0, 2
    for code in ("000001", "000002"):
        cash = float(acct.state.get("cash", 0.0))
        equity = cash + sum(p["qty"] * 10.0 for p in acct.state.get("positions", {}).values())
        market_value = max(0.0, equity - cash)
        budget = min(cash, equity * cash_budget_pct - market_value,
                     equity * cash_budget_pct / max_positions)
        from app.services.paper_account import max_affordable_qty
        qty = min(int(budget / 10.0 // 100) * 100, max_affordable_qty(cash, 10.0))
        if qty < 100:
            continue
        if acct.buy(code, 10.0, qty, name=code).get("status") == "ok":
            filled.append(code)
    assert filled == ["000001", "000002"], f"仍然少买: 只成交了 {filled}"


def test_buy_budget_is_recomputed_per_fill_in_the_live_path():
    """源码棘轮: 预算三要素必须在**循环体内**算。

    行为测试(上一个)证明算法对; 这一个防的是"以后有人图省事又把它提回循环外" ——
    那种回归在只跑一只票的用例里看不出来。
    """
    import inspect

    from app.services.model_runner import DailyRoute
    src = inspect.getsource(DailyRoute._buy_signals)
    body = src.split("for row in rows:", 1)
    assert len(body) == 2, "_buy_signals 的信号循环没找到, 结构变了请更新本用例"
    loop = body[1]
    for token in ("_cash_now", "_exposure_room", "_target", "budget"):
        assert token in loop, f"{token} 不在逐单循环里 —— 预算又变成一次性算的了"
    assert "model.initial_capital * g.max_exposure_pct" not in src, (
        "暴露上限又用回固定初始资金了(应按当前权益并扣掉已有持仓市值)")
