import json
import pathlib
import subprocess
import sys
import textwrap

import polars as pl
import pytest

from app import role

_BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("APP_ROLE", raising=False)
    yield


def test_default_is_all():
    assert role.role() == "all"
    assert role.is_api() and role.is_worker() and role.runs_background()


def test_unknown_role_falls_back_to_all(monkeypatch):
    """非法值退回 all(fail-safe): 拼错一个环境变量不该让进程变成残废。"""
    monkeypatch.setenv("APP_ROLE", "wroker")
    assert role.role() == "all"
    assert role.runs_background() is True


def test_case_and_space_tolerant(monkeypatch):
    monkeypatch.setenv("APP_ROLE", "  WORKER ")
    assert role.role() == "worker"


def test_api_role_does_not_run_background(monkeypatch):
    monkeypatch.setenv("APP_ROLE", "api")
    assert role.is_api() is True
    assert role.is_worker() is False
    assert role.runs_background() is False


def test_worker_role_runs_background_but_not_api(monkeypatch):
    monkeypatch.setenv("APP_ROLE", "worker")
    assert role.is_worker() is True
    assert role.is_api() is False
    assert role.runs_background() is True


def test_api_role_cannot_write_parquet(monkeypatch, tmp_path):
    'api 进程写 parquet 必须**吵着失败**'
    from app.datacore.repository import _atomic_write_parquet

    monkeypatch.setenv("APP_ROLE", "api")
    with pytest.raises(RuntimeError, match="禁止写 parquet"):
        _atomic_write_parquet(pl.DataFrame({"a": [1]}), tmp_path / "x.parquet")


def test_worker_and_all_can_write_parquet(monkeypatch, tmp_path):
    from app.datacore.repository import _atomic_write_parquet

    for r in ("worker", "all"):
        monkeypatch.setenv("APP_ROLE", r)
        out = tmp_path / f"{r}.parquet"
        _atomic_write_parquet(pl.DataFrame({"a": [1]}), out)
        assert out.exists() and pl.read_parquet(out)["a"][0] == 1


def test_no_tmp_leftover_after_guarded_write(monkeypatch, tmp_path):
    """守卫拦截时不该留下临时文件(守卫在写之前)。"""
    from app.datacore.repository import _atomic_write_parquet

    monkeypatch.setenv("APP_ROLE", "api")
    with pytest.raises(RuntimeError):
        _atomic_write_parquet(pl.DataFrame({"a": [1]}), tmp_path / "x.parquet")
    assert not list(tmp_path.glob("*")), f"守卫拦截后留了残留: {list(tmp_path.glob('*'))}"


def test_api_role_cannot_write_decision_log(monkeypatch, tmp_path):
    from app.services.decision_log import log_decision

    monkeypatch.setenv("APP_ROLE", "api")
    with pytest.raises(RuntimeError, match="禁止写决策审计流水"):
        log_decision(tmp_path, {"model_id": "m1", "code": "600000",
                                "decision": "bought", "reason": "测试"})


def test_worker_and_all_can_write_decision_log(monkeypatch, tmp_path):
    from app.services.decision_log import log_decision

    for r in ("worker", "all"):
        monkeypatch.setenv("APP_ROLE", r)
        rid = log_decision(tmp_path / r, {"model_id": "m1", "code": "600000",
                                          "decision": "bought", "reason": "测试"})
        assert rid


def test_mutation_decision_log_guard_removed_lets_api_write(monkeypatch, tmp_path):
    """变异: 守卫恒放行 → api 角色也能写决策日志(不变量失守了)。"""
    from app.services.decision_log import log_decision

    monkeypatch.setenv("APP_ROLE", "api")
    monkeypatch.setattr(role, "assert_can_write_decision_log", lambda: None)
    rid = log_decision(tmp_path, {"model_id": "m1", "code": "600000",
                                  "decision": "bought", "reason": "测试"})
    assert rid, "变异版本没写成, 说明本用例没测到点子上"


def test_api_role_cannot_write_news_parquet(monkeypatch, tmp_path):
    import polars as pl

    from app.services.news_sync import _atomic_write as sync_atomic_write

    monkeypatch.setenv("APP_ROLE", "api")
    with pytest.raises(RuntimeError, match="禁止写 news/news_ai parquet"):
        sync_atomic_write(pl.DataFrame({"a": [1]}), tmp_path / "news.parquet")


def test_api_role_cannot_write_news_ai_parquet(monkeypatch, tmp_path):
    import polars as pl

    from app.services.news_ai import _atomic_write as ai_atomic_write

    monkeypatch.setenv("APP_ROLE", "api")
    with pytest.raises(RuntimeError, match="禁止写 news/news_ai parquet"):
        ai_atomic_write(pl.DataFrame({"a": [1]}), tmp_path / "news_ai.parquet")


def test_worker_and_all_can_write_news_parquet(monkeypatch, tmp_path):
    import polars as pl

    from app.services.news_ai import _atomic_write as ai_atomic_write
    from app.services.news_sync import _atomic_write as sync_atomic_write

    for r in ("worker", "all"):
        monkeypatch.setenv("APP_ROLE", r)
        out1 = tmp_path / f"{r}_news.parquet"
        out2 = tmp_path / f"{r}_news_ai.parquet"
        sync_atomic_write(pl.DataFrame({"a": [1]}), out1)
        ai_atomic_write(pl.DataFrame({"a": [1]}), out2)
        assert out1.exists() and out2.exists()


def test_mutation_news_guard_removed_lets_api_write(monkeypatch, tmp_path):
    """变异: 守卫恒放行 → api 角色也能写 news parquet(双写风险回来了)。"""
    import polars as pl

    from app.services.news_sync import _atomic_write as sync_atomic_write

    monkeypatch.setenv("APP_ROLE", "api")
    monkeypatch.setattr(role, "assert_can_write_news", lambda: None)
    out = tmp_path / "news.parquet"
    sync_atomic_write(pl.DataFrame({"a": [1]}), out)
    assert out.exists(), "变异版本没写成, 说明本用例没测到点子上"


def test_quote_service_start_is_noop_for_api(monkeypatch):
    from app.services.quote_service import QuoteService

    monkeypatch.setenv("APP_ROLE", "api")
    qs = QuoteService()
    qs.start()
    assert qs._running is False, "api 角色不该启动行情轮询线程"


def test_mutation_guard_removed_lets_api_write(monkeypatch, tmp_path):
    """变异: 守卫恒放行 → api 角色也能写 parquet(双写风险回来了)。"""
    monkeypatch.setenv("APP_ROLE", "api")
    monkeypatch.setattr(role, "assert_can_write_parquet", lambda: None)
    from app.datacore.repository import _atomic_write_parquet

    out = tmp_path / "x.parquet"
    _atomic_write_parquet(pl.DataFrame({"a": [1]}), out)
    assert out.exists(), "变异版本没写成, 说明本用例没测到点子上"


def test_mutation_runs_background_always_true(monkeypatch):
    """变异: runs_background 恒 True → api 进程会把调度器也拉起来。"""
    monkeypatch.setenv("APP_ROLE", "api")
    assert role.runs_background() is False
    monkeypatch.setattr(role, "runs_background", lambda: True)
    assert role.runs_background() is True


def _lifespan_source_lines() -> list[str]:
    import inspect

    from app import main as main_mod
    return inspect.getsource(main_mod.lifespan).splitlines()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _call_is_nested_under_guard(lines: list[str], guard_line: str, call_needle: str) -> bool:
    """`call_needle` 出现的那一行, 是否嵌套在 `line.strip() == guard_line` 那个
    if 语句的语句块内(靠缩进判定块边界: 遇到缩进 <= guard 缩进的非空行即出块)。"""
    n = len(lines)
    i = 0
    while i < n:
        if lines[i].strip() == guard_line:
            guard_indent = _indent(lines[i])
            j = i + 1
            while j < n:
                nxt = lines[j]
                if nxt.strip() == "":
                    j += 1
                    continue
                if _indent(nxt) <= guard_indent:
                    break
                if call_needle in nxt:
                    return True
                j += 1
        i += 1
    return False


_BG_GUARD = "if role.runs_background():"
_API_GUARD = "if role.is_api():"


def test_news_compaction_is_worker_role_gated():
    'news compaction 写 news.parquet/news_ai.parquet, 与 assert_can_write_parquet'
    lines = _lifespan_source_lines()
    assert _call_is_nested_under_guard(lines, _BG_GUARD, "compact_news(store.data_dir)")


def test_legacy_news_seed_merge_is_worker_role_gated():
    """旧平台新闻AI合并同样写 parquet, 必须挂在 runs_background() 下。"""
    lines = _lifespan_source_lines()
    assert _call_is_nested_under_guard(lines, _BG_GUARD, "_n_new.write_parquet(_np)")


def test_monitor_rule_migration_and_load_are_worker_role_gated():
    '监控规则迁移(写文件)与装载(灌进内存态供触发评估用)必须挂在'
    lines = _lifespan_source_lines()
    assert _call_is_nested_under_guard(
        lines, _BG_GUARD, "mr_store.migrate_strategy_monitors(store.data_dir, ids, names)")
    assert _call_is_nested_under_guard(lines, _BG_GUARD, "monitor_engine.set_rules(rules)")


def test_snapshot_prewarm_is_api_role_gated_not_worker():
    '快照预热刻意用 role.is_api(), 不是 role.runs_background()'
    lines = _lifespan_source_lines()
    assert _call_is_nested_under_guard(lines, _API_GUARD, "compat_api.warm_snapshot(app)")


    assert not _call_is_nested_under_guard(lines, _BG_GUARD, "compat_api.warm_snapshot(app)")


def test_mutation_call_outside_guard_is_detected():
    '检测函数自证: 调用点若挪到 if 块外(等价于修复前"4处无条件跑"的真实结构),'
    buggy_lines = [
        "async def lifespan(app):",
        "    if role.runs_background():",
        "        do_something_else()",
        "    compact_news(store.data_dir)",
    ]
    assert not _call_is_nested_under_guard(buggy_lines, _BG_GUARD, "compact_news(store.data_dir)")

    fixed_lines = [
        "async def lifespan(app):",
        "    if role.runs_background():",
        "        compact_news(store.data_dir)",
    ]
    assert _call_is_nested_under_guard(fixed_lines, _BG_GUARD, "compact_news(store.data_dir)")


def _probe_role_routes(app_role: str, mutate_guard: bool = False) -> dict:
    '子进程里以给定 APP_ROLE 重新 import app.main, 探测路由表 + 一次真实请求'
    setup = textwrap.dedent(f"""
        import os, sys
        os.environ["APP_ROLE"] = {app_role!r}
        sys.path.insert(0, {str(_BACKEND_DIR)!r})
        _MUTATE_GUARD = {mutate_guard!r}
    """)

    body = textwrap.dedent("""
        import json
        from app import role as role_mod
        if _MUTATE_GUARD:
            role_mod.is_api = lambda: True
        from app.api import auth as auth_api
        auth_api._is_direct_local = lambda request: True  # 绕开鉴权中间件, 只测路由注册本身
        from app.main import app
        from fastapi.testclient import TestClient

        biz_paths = {getattr(r, "path", "") for r in app.routes}
        client = TestClient(app, raise_server_exceptions=False)
        r_health = client.get("/health")
        r_biz = client.get("/api/data/version")
        ct = r_biz.headers.get("content-type", "")
        has_version_key = False
        if ct.startswith("application/json"):
            try:
                has_version_key = "version" in r_biz.json()
            except Exception:
                has_version_key = False
        result = {
            "health_status": r_health.status_code,
            "biz_route_in_table": "/api/data/version" in biz_paths,
            "biz_status": r_biz.status_code,
            "biz_content_type": ct,
            "biz_body_has_version_key": has_version_key,
        }
        print("RESULT " + json.dumps(result))
    """)
    proc = subprocess.run([sys.executable, "-c", setup + body],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, (
        f"探测子进程异常退出(rc={proc.returncode}):\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}")
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    raise AssertionError(f"子进程没有打出 RESULT 行, 原始输出:\n{proc.stdout}")


def test_worker_role_does_not_register_business_routers():
    'worker 角色: /health 探活正常, 但抽样的业务路由(/api/data/version)必须'
    r = _probe_role_routes("worker")
    assert r["health_status"] == 200, "worker 角色下 /health 探活必须正常"
    assert r["biz_route_in_table"] is False, "worker 角色不该注册业务路由"
    assert r["biz_body_has_version_key"] is False, (
        "回归校验失败，请检查上方断言")


@pytest.mark.parametrize("app_role", ["all", "api"])
def test_all_and_api_role_register_business_routers(app_role):

    r = _probe_role_routes(app_role)
    assert r["health_status"] == 200
    assert r["biz_route_in_table"] is True
    assert r["biz_body_has_version_key"] is True


def test_mutation_router_guard_removed_lets_worker_serve_business_routes():
    """变异自证: 把 role.is_api 恒改成 True(模拟守卫被删/写反), worker 角色下
    业务路由应该重新出现在路由表里——证明上面两个测试真的在测这条 if 守卫,
    不是凑巧测到了别的东西。"""
    r = _probe_role_routes("worker", mutate_guard=True)
    assert r["biz_route_in_table"] is True, "变异版本没有让业务路由重新注册, 说明本用例没测到点子上"
