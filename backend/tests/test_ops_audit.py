from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace

from app.services import ops_audit
from app.services.quant_models import Genome, ModelStore, QuantModel

APP = pathlib.Path(__file__).resolve().parents[1] / "app"


def _nn(mid, status="candidate", listed=False):
    return QuantModel(
        id=mid, name=mid, source="nn",
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance",
                              "model_kind": "bar_nn_portfolio"},
                      holding_days=5, max_positions=5),
        initial_capital=30000.0, status=status, listed=listed)


def _rows(dd):
    return ops_audit.read(dd, limit=1000)["items"]


def test_listing_flip_leaves_from_to_trail(tmp_path):
    """8-17 悬案的直接解药: 上架/下架必留 from→to, 谁都别想再无痕。"""
    st = ModelStore(str(tmp_path))
    m = _nn("m_x")
    st.save(m)
    m2 = st.get("m_x")
    m2.listed = True
    m2.status = "active"
    st.save(m2)

    acts = [(r["action"], r["detail"]) for r in _rows(tmp_path)]
    assert any(a == "model_created" for a, _ in acts)
    chg = next(d for a, d in acts if a == "model_state_change")
    assert chg["model_id"] == "m_x"
    assert chg["changes"]["listed"] == [False, True]
    assert chg["changes"]["status"] == ["candidate", "active"]


def test_metrics_only_save_is_not_logged(tmp_path):
    """指标类高频更新不入账 —— 账本回答"谁上架的", 不是流水账。"""
    st = ModelStore(str(tmp_path))
    st.save(_nn("m_y"))
    n0 = len(_rows(tmp_path))
    m = st.get("m_y")
    m.metrics.sharpe = 1.23
    st.save(m)
    assert len(_rows(tmp_path)) == n0, "只改指标不该产生状态跳变记录"


def test_rebind_weights_is_logged(tmp_path):
    """换绑权重(artifact_digests)= 换打分网络, 必须留痕(8-17 当天就发生过)。"""
    st = ModelStore(str(tmp_path))
    st.save(_nn("m_z"))
    m = st.get("m_z")
    m.artifact_digests = {"bar_nn_weights.npz": "a" * 64}
    st.save(m)
    chg = next(r["detail"] for r in _rows(tmp_path)
               if r["action"] == "model_state_change")
    assert "artifact_digests" in chg["changes"]


def _run_task(monkeypatch, dd, body):
    from app.api import remote
    monkeypatch.setattr(remote, "_check", lambda *a, **k: None)
    req = SimpleNamespace(
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(
            repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(dd))),
            strategy_engine=None)))
    return remote.run_task(req, body)


def test_writes_task_is_logged_readonly_is_not(tmp_path, monkeypatch):
    dd = tmp_path / "data"
    dd.mkdir()
    st = ModelStore(str(dd))
    st.save(_nn("m_t"))
    base = len([r for r in _rows(dd) if r["actor"] == "remote_api"])

    _run_task(monkeypatch, dd, {"task": "list_models"})
    assert len([r for r in _rows(dd) if r["actor"] == "remote_api"]) == base

    _run_task(monkeypatch, dd, {"task": "set_listed",
                                "model_id": "m_t", "listed": True})
    recs = [r for r in _rows(dd) if r["actor"] == "remote_api"]
    assert len(recs) == base + 1
    assert recs[0]["action"] == "task:set_listed"
    assert recs[0]["detail"]["model_id"] == "m_t" and recs[0]["ok"] is True


def test_failed_write_attempt_is_logged(tmp_path, monkeypatch):
    """③ 失败的写也要记: 试图改而没改成, 同样是需要留痕的操作。"""
    import pytest
    from fastapi import HTTPException
    dd = tmp_path / "data"
    dd.mkdir()
    with pytest.raises(HTTPException):
        _run_task(monkeypatch, dd, {"task": "set_listed",
                                    "model_id": "m_ghost", "listed": True})
    recs = [r for r in _rows(dd) if r["actor"] == "remote_api"]
    assert recs and recs[0]["ok"] is False and recs[0]["error"]


def test_secrets_never_enter_the_ledger(tmp_path):
    ops_audit.record(tmp_path, actor="t", action="x", detail={
        "api_key": "sk-12345", "PASSWORD": "p", "biying_license": "L",
        "nested": {"token": "tt", "keep": "ok"}, "model_id": "m_1"})
    raw = next((pathlib.Path(tmp_path) / "ops_audit").glob("*.jsonl")).read_text("utf-8")
    for leak in ("sk-12345", '"p"', '"L"', '"tt"'):
        assert leak not in raw, f"敏感值泄进账本: {leak}"
    rec = json.loads(raw.strip())
    assert rec["detail"]["model_id"] == "m_1"
    assert rec["detail"]["nested"]["keep"] == "ok"


def test_huge_payloads_are_truncated(tmp_path):
    ops_audit.record(tmp_path, actor="t", action="x", detail={
        "curve": list(range(10000)), "note": "多" * 999})
    rec = json.loads(next((pathlib.Path(tmp_path) / "ops_audit").glob("*.jsonl"))
                     .read_text("utf-8").strip())
    assert "10000项列表" in str(rec["detail"]["curve"])
    assert len(rec["detail"]["note"]) < 300


def test_http_should_log_matrix():
    f = ops_audit.should_log_http
    assert f("POST", "/api/models/m_1/list") is True
    assert f("DELETE", "/api/news/1") is True
    assert f("GET", "/api/models") is False
    assert f("POST", "/api/remote/task") is False
    assert f("POST", "/api/auth/login") is False
    assert f("POST", "/healthz") is False


def test_middleware_is_actually_in_the_request_pipeline():
    '棘轮: ops_audit_middleware 必须**真的挂进 app 的请求管道**'
    from app.main import app
    names = []
    for mw in app.user_middleware:
        f = getattr(mw, "kwargs", {}).get("dispatch") or getattr(mw, "options", {}).get("dispatch")
        if f is not None:
            names.append(getattr(f, "__name__", ""))
        names.append(getattr(getattr(mw, "cls", None), "__name__", ""))
    assert any(n == "ops_audit_middleware" for n in names), (
        f"ops_audit_middleware 不在请求管道里(当前: {[n for n in names if n]}) —— "
        "函数体存在但没挂 @app.middleware = 死代码, HTTP 审计零记录")

    src = (APP / "main.py").read_text(encoding="utf-8")
    body = src.split("async def ops_audit_middleware")[1].split("async def auth_middleware")[0]
    assert "to_thread" in body, "账本写盘必须 to_thread(铁律3)"


def test_task_layer_consults_registry_writes_flag():
    '棘轮: 任务层必须按注册表 writes **自动**分流(opt-out), 不是硬编码白名单'
    import ast
    src = (APP / "api" / "remote" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(f for f in ast.walk(tree)
              if isinstance(f, ast.FunctionDef) and f.name == "_run_task_body")

    reads_writes = any(isinstance(n, ast.Attribute) and n.attr == "writes"
                       for n in ast.walk(fn))
    assert reads_writes, (
        "任务层没有读取注册表的 writes 属性 —— 审计从 opt-out 退化成人肉白名单, "
        "新任务标了写性也不会自动入账")
    assert "ops_audit" in src


def test_high_risk_remote_endpoints_are_no_longer_exempt():

    assert ops_audit.should_log_http("POST", "/api/remote/update") is True
    assert ops_audit.should_log_http("POST", "/api/remote/migrate_pull") is True
    assert ops_audit.should_log_http("GET", "/api/remote/backup") is False
    assert ops_audit.should_log_http("POST", "/api/remote/task") is False


def test_remote_api_key_actor_is_identified():
    """X-API-Key 与前端/管理员是独立身份体系, 必须能标出来, 不能记成 unauth
    (那和'谁都没鉴权'混为一谈, 审计价值大打折扣)。"""
    req = SimpleNamespace(headers={"X-API-Key": "whatever"}, state=SimpleNamespace(),
                          cookies={})
    assert ops_audit.resolve_actor(req) == "remote_api"


def test_query_string_secrets_are_redacted():
    q = ops_audit.sanitize_query("api_key=sk-123&model_id=m_1&Token=tt")
    assert "sk-123" not in q and "tt" not in q
    assert "model_id=m_1" in q
