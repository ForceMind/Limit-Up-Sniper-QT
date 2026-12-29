from __future__ import annotations

import threading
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


    class _NoStrategies:
        def run(self, *a, **k):
            raise RuntimeError("unknown strategy(测试桩)")

        def get(self, *a, **k):
            raise RuntimeError("unknown strategy(测试桩)")

    app.state.strategy_engine = _NoStrategies()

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


def _daily_model(mid="m_d1", listed=True, status="active"):
    from app.services.quant_models import Genome, QuantModel
    return QuantModel(id=mid, name="日线模型", source="test", listed=listed, status=status,
                      genome=Genome(strategy_id="momentum_breakout"))


def _intraday_model(mid="m_i1", listed=True, status="active"):
    from app.services.quant_models import Genome, QuantModel
    return QuantModel(id=mid, name="盘中模型", source="test", listed=listed, status=status,
                      genome=Genome(strategy_id="intraday_news"))


def test_stored_daily_model_is_not_treated_as_trading():
    """存量记录不经过任何 API 入口 —— 闸必须长在"所有执行器都要问"的那个函数上。"""
    from app.services.quant_models import in_trading_state, is_model_trading
    m = _daily_model()
    assert in_trading_state(m) is True, "标志位确实是交易态(这正是问题所在)"
    assert is_model_trading(m) is False, "存量日线模型仍被认作在交易 —— 运行时兜底没生效"


def test_intraday_model_still_trades():
    """日线模型的上架限制不拦截盘中路由。"""
    from app.services.quant_models import is_model_trading
    assert is_model_trading(_intraday_model()) is True


def test_run_all_listed_skips_gated_daily_model_and_says_why(tmp_path):

    from app.services import model_runner as mr
    from app.services.quant_models import ModelStore
    ModelStore(str(tmp_path)).save(_daily_model("m_stale_daily"))

    res = mr.run_all_listed(data_dir=str(tmp_path), store=ModelStore(str(tmp_path)),
                            strategy_engine=object(), last_prices_fn=lambda codes: {},
                            as_of=date(2026, 7, 15))
    assert res["ran"] == 0, f"存量日线模型仍然运行了: {res}"

    assert res.get("gated") == ["m_stale_daily"], f"被拦下的模型没有出现在结果里: {res}"


def test_delist_does_not_land_on_a_still_trading_status(tmp_path, client):
    """下架分支 `active→running`: running 仍是交易态, 过不了闸的必须落 candidate。"""
    from app.services import auth as auth_service
    from app.services.quant_models import ModelStore
    store = ModelStore(str(tmp_path))
    store.save(_daily_model("m_delist", listed=True, status="active"))
    tok = auth_service.verify_and_create_session("admin-pw-123456", username="admin")
    client.cookies.set("tf_session", tok)

    r = client.post("/api/models/m_delist/list", json={"listed": False})
    assert r.status_code == 200, f"下架接口调用失败: {r.status_code} {r.text[:200]}"
    got = ModelStore(str(tmp_path)).get("m_delist")
    assert got.listed is False
    assert got.status != "running", "下架落进了仍在交易的 running 态"


def _front_html() -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / "user_frontend"
            / "index.html").read_text(encoding="utf-8")


def test_frontend_has_three_state_identity():
    html = _front_html()
    assert "authState: 'unknown'" in html, "身份初始值不是 unknown(仍是乐观二态)"
    assert "isLoggedIn() { return this.authState === 'authenticated'; }" in html, \
        "isLoggedIn 还在看本地用户名, 而不是服务端确认过的状态"
    assert "authState = 'anonymous'" in html and "authState = 'authenticated'" in html


def test_frontend_blocks_private_requests_while_identity_unknown():

    html = _front_html()
    assert "_isPublicApi" in html, "没有公开接口白名单, 无法只拦私有请求"
    assert "this.authState === 'unknown' && !this._isPublicApi(url)" in html, \
        "api() 里没有 unknown 拦截 —— fail-open 还在"


def test_frontend_retries_identity_so_unknown_is_not_a_dead_state():
    """unknown 时自动刷新不跑, 若没人再问一次身份, 用户只能手动刷页面。"""
    html = _front_html()
    assert "if (this.identityUnknown)" in html, "没有在定时器里重试身份确认"


def test_cold_locks_is_a_hard_cap_even_when_all_are_held():

    from app.services import front_snapshot as fs
    fs.clear()
    release = threading.Event()
    ok, busy = [0], [0]

    def slow():
        release.wait(10.0)
        return {"v": 1}

    def worker(i):
        try:
            fs.get_or_stale(f"hard{i}", slow, ttl=999.0)
            ok[0] += 1
        except fs.SnapshotBusy:
            busy[0] += 1

    ts = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(80)]
    try:
        for t in ts:
            t.start()

        for _ in range(50):
            if ok[0] + busy[0] >= 60:
                break
            release.wait(0.05)
        assert len(fs._COLD_LOCKS) <= fs._MAX_COLD_LOCKS, (
            f"注册表越过硬上限: {len(fs._COLD_LOCKS)} > {fs._MAX_COLD_LOCKS}")
        assert fs._admitted[0] <= fs._MAX_WAITERS, (
            f"占着请求线程的数量越过准入上限: {fs._admitted[0]} > {fs._MAX_WAITERS}")
        assert busy[0] > 0, "过载时没有任何请求被快速拒绝 —— 说明还在排队占线程"
    finally:
        release.set()
        for t in ts:
            t.join(timeout=10)
        fs.clear()


def test_admission_happens_before_taking_the_key_lock():
    """源码棘轮: 准入必须在 `_cold_lock(key)` **之前** —— 顺序反了就又变成排队占线程。"""
    import inspect

    from app.services import front_snapshot as fs
    src = inspect.getsource(fs.get_or_stale)
    assert "_ADMIT_LOCK" in src and "_cold_lock(key)" in src
    assert src.index("_ADMIT_LOCK") < src.index("_cold_lock(key)"), \
        "准入在占 key 锁之后 —— 过载时请求线程仍会堆积"


def test_logout_fails_loudly_when_revoke_fails(client, monkeypatch):
    """撤销失败必须非 2xx 且**不删 cookie** —— 否则界面显示游客而 cookie 仍有效。"""
    _register(client, "alice", "secret123")
    from app.services import frontend_users

    def boom(*a, **k):
        raise OSError("磁盘写失败")

    monkeypatch.setattr(frontend_users, "revoke_token", boom)
    res = client.post("/api/auth/logout", json={"scope": "frontend"})
    assert res.status_code >= 500, f"撤销失败却报成功: {res.status_code} {res.text[:200]}"
    assert "set-cookie" not in {k.lower() for k in res.headers}, "撤销失败还是把 cookie 删了"

    assert client.get("/api/front/session").json()["authenticated"] is True


def test_logout_succeeds_normally(client):
    _register(client, "bob", "secret123")
    assert client.post("/api/auth/logout", json={"scope": "frontend"}).status_code == 200
    assert client.get("/api/front/session").json()["authenticated"] is False


def test_frontend_logout_does_not_kill_the_admin_session(client):
    """两域解耦: 用户端退出不该把同浏览器的管理端会话一起注销。"""
    from app.services import auth as auth_service
    _register(client, "carol", "secret123")
    admin_tok = auth_service.verify_and_create_session("admin-pw-123456", username="admin")
    client.cookies.set("tf_session", admin_tok)

    client.post("/api/auth/logout", json={"scope": "frontend"})
    assert auth_service.is_valid_session(admin_tok) is True, \
        "用户端退出把管理端会话也注销了(两个登录域被这个端点绑在一起)"


def test_frontend_sends_scope_on_logout():
    assert "scope: 'frontend'" in _front_html(), "页面退出没带 scope, 会牵连管理端会话"


def test_anonymous_public_snapshot_writes_nothing(client, tmp_path):

    paper = tmp_path / "paper"
    before = sorted(p.name for p in paper.glob("*.json")) if paper.exists() else []
    res = client.get("/api/front/public_snapshot")
    assert res.status_code == 200
    after = sorted(p.name for p in paper.glob("*.json")) if paper.exists() else []
    assert before == after, f"匿名只读接口写了账户文件: 新增 {set(after) - set(before)}"


def test_anonymous_snapshot_does_not_leak_login_only_blocks(client):
    """页面明确"登陆后查看"的内容, 后端就不该给匿名调用方。"""
    body = client.get("/api/front/public_snapshot").json()
    assert body["recommendations"]["items"] == [], "匿名拿到了买入计划"
    assert body["strategy_models"]["items"] == [], "匿名拿到了策略模型(含组合持仓/实盘指标)"
    assert body["recommendations"].get("requires_login") is True, \
        "空值没带原因标记, 以后会被人当成数据缺失去'修'"

    for k in ("frontend_profile", "followed_model", "model_readiness"):
        assert not body[k], f"{k} 在匿名响应里不是空的"
    assert body["subscriptions"] == []
    assert body["trading_account"]["total_asset"] == 0


def test_public_projection_is_additive_not_subtractive():

    import inspect

    from app.api.user_bff import snapshot as compat

    src = inspect.getsource(compat._public_projection)
    body = src.split('"""')
    code = body[0] + ("".join(body[2:]) if len(body) > 2 else "")
    assert "_snapshot_payload" not in code, "公共投影又去调私有快照构建器了(减法回来了)"
    assert "_account_payload" not in code, "公共投影构造了账户对象(写副作用的来源)"


def test_history_view_detection():
    from app.api.compat import is_history_view
    today = date.today().isoformat()
    assert is_history_view("") is False
    assert is_history_view(today) is False
    assert is_history_view((date.today() - timedelta(days=3)).isoformat()) is True


def test_history_snapshot_marks_current_scope_blocks(client):
    """历史日期下, 做不到回放的板块必须带来源标记 + 顶层横幅文案。

    不清空(那让"这天没数据"与"不支持回放"分不开), 但绝不冒充成那天的数据。
    """
    past = (date.today() - timedelta(days=5)).isoformat()
    body = client.get(f"/api/front/public_snapshot?as_of={past}").json()

    assert body["news"].get("data_scope") == "as_of"
    for blk in ("market_sentiment", "market_breadth"):
        assert body[blk].get("data_scope") == "current", f"{blk} 冒充了历史口径"
        assert body[blk].get("data_scope_note"), f"{blk} 标了 scope 却没说明原因"


def test_anonymous_history_view_also_gets_the_banner(client):

    past = (date.today() - timedelta(days=5)).isoformat()
    body = client.get(f"/api/front/public_snapshot?as_of={past}").json()
    assert body.get("history_notice"), "匿名历史视图没有 history_notice, 前端拿不到横幅"
    assert "market_sentiment" in body["history_notice"]["current_scope_blocks"]


def test_today_view_has_no_history_marks(client):
    """当下视图不该出现这些标记 —— 否则每天都挂着一条"这是历史"的横幅。"""
    body = client.get("/api/front/public_snapshot").json()
    for blk in ("market_sentiment", "market_breadth"):
        assert body[blk].get("data_scope") != "current", f"{blk} 在今日视图被标成 current"


def test_frontend_shows_the_history_notice():
    """后端标了而页面不显示 = 等于没标。"""
    html = _front_html()
    assert "historyNotice" in html and "history_notice" in html, "页面没有接住历史口径横幅"


_ACCOUNT_LIKE_KEYS = ("position", "holding", "model_id", "strategy_id", "cash",
                     "buy_weight", "portfolio", "account_id", "sharpe", "drawdown")


def _walk_leaves(obj, path=""):
    """展开一个 JSON 结构, 逐叶子产出 (路径, 值)。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_leaves(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_leaves(v, f"{path}[{i}]")
    else:
        yield path, obj


@pytest.fixture
def offline_public_market(monkeypatch):
    import polars as pl

    from app.services import index_sources

    quote = {"symbol": "000001.SH", "name": "示例指数", "last_price": 1200.0, "change_pct": 0.5}
    monkeypatch.setattr(index_sources, "index_realtime", lambda: ([quote], "test-fixture"))

    def index_history(symbols, days):
        sample = pl.DataFrame({"symbol": [symbols[0]], "date": [date.today()], "close": [1200.0]})
        return sample, "test-fixture"

    monkeypatch.setattr(index_sources, "index_history", index_history)
    monkeypatch.setattr(index_sources, "stock_realtime", lambda symbols: ({}, "test-fixture"))


def test_public_surface_has_no_nonempty_account_or_model_data(client, offline_public_market):
    """中间件白名单里每一条匿名可达路径, 命中敏感字段名的叶子必须是"空值"。

    "空值"= 空字符串/0/False/None/空容器。非空就是真数据泄露, 而不是占位符。
    """
    from app import main as m
    for path in m.FRONT_PUBLIC_PATHS:

        url = f"{path}?sector=x" if path == "/api/quant/sector_detail" else path
        res = client.get(url)
        if res.status_code != 200:
            continue
        body = res.json()
        for leaf_path, val in _walk_leaves(body):
            key = leaf_path.rsplit(".", 1)[-1].split("[")[0]
            if not any(s in key.lower() for s in _ACCOUNT_LIKE_KEYS):
                continue
            is_empty = val in (None, "", 0, False) or (isinstance(val, (list, dict)) and not val)
            assert is_empty, (
                f"{path} 的 {leaf_path} 命中敏感字段名却带真实值({val!r}) —— "
                "未登录页面看不到的数据不该从任何接口能查到")


def test_front_public_paths_are_all_reachable_without_any_credential(client, offline_public_market):
    """反向锁: 白名单里的路径必须真的不需要凭证 —— 否则清单和实际行为脱节而没人发现。"""
    from app import main as m
    client.cookies.clear()
    for path in m.FRONT_PUBLIC_PATHS:
        url = f"{path}?sector=x" if path == "/api/quant/sector_detail" else path
        res = client.get(url)
        assert res.status_code != 401, f"{path} 在白名单里却要求登录, 清单已经脱节"
