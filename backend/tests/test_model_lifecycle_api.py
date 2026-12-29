'模型生命周期时间线 `GET /api/models/{id}/lifecycle`(阶段2 后端 4/4)'
from __future__ import annotations

import json
import logging
import shutil
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import models as models_api
from app.api import models_runtime as mr_api

_MID = "m_lc00000001"
_OTHER = "m_lc00000002"


@pytest.fixture
def env(tmp_path):
    app = FastAPI()
    app.include_router(mr_api.router)
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _make_model(dd, mid=_MID, *, created_at="2026-07-01T00:00:00+00:00", listed=True):
    from app.services.quant_models import Genome, ModelStore, QuantModel
    m = QuantModel(id=mid, name="生命周期测试模型", source="test",
                   genome=Genome(strategy_id="example_ma_golden_cross", params={},
                                 max_positions=5),
                   status="active", listed=listed, initial_capital=100_000.0,
                   created_at=created_at,
                   trial_started_at="2026-08-19", listed_at="2026-08-20T02:00:00+00:00")
    return ModelStore(str(dd)).save(m)


_ROWS = [
    {"ts": "2026-08-20T10:00:00+08:00", "actor": "store", "action": "model_created",
     "detail": {"model_id": _MID, "name": "生命周期测试模型",
                "status": "candidate", "listed": False}, "ok": True},
    {"ts": "2026-08-21T09:30:00+08:00", "actor": "front:某用户",
     "action": f"http:POST /api/models/{_MID}/list",
     "detail": {"query": "", "ms": 12, "status": 200}, "ok": True},
    {"ts": "2026-08-21T09:30:01+08:00", "actor": "store", "action": "model_state_change",
     "detail": {"model_id": _MID,
                "changes": {"listed": [False, True], "status": ["running", "active"],
                            "initial_capital": [100000.0, 300000.0]}}, "ok": True},
    {"ts": "2026-08-22T20:00:00+08:00", "actor": "remote_api", "action": "task:set_listed",
     "detail": {"model_id": _MID, "listed": False}, "ok": True},

    {"ts": "2026-08-23T10:00:00+08:00", "actor": "store", "action": "model_state_change",
     "detail": {"model_id": _OTHER, "changes": {"listed": [True, False]}}, "ok": True},
]


def _write_audit(dd, rows=None):
    """重写审计账: 先清掉 ModelStore.save 自己落的那条(ts 是"现在", 会让断言抖动)。"""
    d = dd / "ops_audit"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / "2026-08.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in (rows or _ROWS)) + "\n",
        encoding="utf-8")


def _get(env, mid=_MID):
    r = env.client.get(f"/api/models/{mid}/lifecycle")
    assert r.status_code == 200, r.text
    return r.json()


def test_returns_model_timestamps_and_ascending_events(env):
    _make_model(env.dd)
    _write_audit(env.dd)
    body = _get(env)
    ts = body["model_timestamps"]
    assert set(ts) == {"created_at", "trial_started_at", "listed_at", "updated_at"}
    assert ts["trial_started_at"] == "2026-08-19"
    stamps = [e["ts"] for e in body["events"]]
    assert stamps == sorted(stamps), "事件必须按时间升序"
    assert body["total"] == 4, f"该模型 4 条事件(另一个模型的那条不算): {stamps}"
    for e in body["events"]:
        for k in ("ts", "actor", "action", "description", "detail", "ok"):
            assert k in e, f"事件缺字段 {k}"


def test_other_models_events_are_not_mixed_in(env):
    _make_model(env.dd)
    _make_model(env.dd, _OTHER)
    _write_audit(env.dd)
    assert all(_OTHER not in json.dumps(e["detail"], ensure_ascii=False)
               for e in _get(env)["events"])
    other = _get(env, _OTHER)
    assert other["total"] == 1 and other["events"][0]["action"] == "model_state_change"


def test_descriptions_are_chinese_and_readable(env):
    _make_model(env.dd)
    _write_audit(env.dd)
    by_action = {e["action"]: e["description"] for e in _get(env)["events"]}
    assert "创建模型" in by_action["model_created"]
    chg = by_action["model_state_change"]
    assert "上架 未上架→已上架" in chg and "状态 试运行→启用" in chg, chg
    assert "资金档 100000.0→300000.0" in chg
    assert by_action[f"http:POST /api/models/{_MID}/list"] == "后台操作: 上架/下架"
    assert by_action["task:set_listed"] == "远程任务: 上架/下架"


def test_http_path_events_are_matched_by_model_id_in_path(env):
    """HTTP 中间件**不记请求体**, model_id 只在路径里 —— 靠 detail 匹配会整条漏掉。"""
    _make_model(env.dd)
    _write_audit(env.dd, [_ROWS[1]])
    assert _get(env)["total"] == 1


def test_audit_coverage_start_is_declared(env):
    _make_model(env.dd)
    _write_audit(env.dd)
    body = _get(env)
    assert body["audit_since"] == "2026-08-20T10:00:00+08:00"
    assert body["audit_since_status"] == "first_record"
    assert body["audit_ledger_started"] == "2026-08-18"
    assert "不代表" in body["audit_coverage_note"], "必须点明空白≠没发生"
    assert body["model_predates_audit"] is True
    assert any("空白" in w for w in body["warnings"]), body["warnings"]
    assert body["audit_months"] == ["2026-08"]


def test_model_created_after_audit_start_is_not_flagged(env):
    _make_model(env.dd, created_at="2026-08-25T00:00:00+00:00")
    _write_audit(env.dd)
    body = _get(env)
    assert body["model_predates_audit"] is False
    assert not [w for w in body["warnings"] if "空白" in w]


def test_predates_comparison_parses_timezones(env):
    'UTC 的模型时间戳 vs 北京时间的审计 ts: **同一时刻**不许判成"模型更早"'
    _make_model(env.dd, created_at="2026-08-20T02:00:00+00:00")
    _write_audit(env.dd)
    body = _get(env)
    assert body["audit_since"] == "2026-08-20T10:00:00+08:00"
    assert body["model_predates_audit"] is False, (
        "按字符串比了时间 —— 同一时刻的 UTC 与北京时间被判成一前一后")


def test_no_audit_ledger_is_honest_and_creates_nothing(env):
    """没有账本时: 如实报 no_audit_ledger, 且**不许**把目录建出来(那是写)。"""
    _make_model(env.dd)
    shutil.rmtree(env.dd / "ops_audit", ignore_errors=True)
    body = _get(env)
    assert body["audit_since"] is None
    assert body["audit_since_status"] == "no_audit_ledger"
    assert body["events"] == [] and body["total"] == 0
    assert body["warnings"], "一条记录都没有必须说出来, 不能给个空列表了事"
    assert not (env.dd / "ops_audit").exists(), (
        "lifecycle 触发了 ops_audit._dir() 的 mkdir —— 只读接口不许建目录")


def test_lifecycle_does_not_create_audit_dir(env):
    """上一条的判据单列一个名字, 便于将来定位(只读纪律的专用棘轮)。"""
    _make_model(env.dd)
    shutil.rmtree(env.dd / "ops_audit", ignore_errors=True)
    _get(env)
    assert not (env.dd / "ops_audit").exists()


def test_unknown_model_404(env):
    r = env.client.get("/api/models/m_nope/lifecycle")
    assert r.status_code == 404 and "模型不存在" in r.text


def test_actor_is_returned_but_never_logged(env, caplog):
    _make_model(env.dd)
    _write_audit(env.dd)
    with caplog.at_level(logging.DEBUG):
        body = _get(env)
    actors = {e["actor"] for e in body["events"]}
    assert "front:某用户" in actors, "管理后台内部用, actor 原样返回"
    assert "某用户" not in caplog.text, "actor 里的真实用户名进了日志"
    assert "某用户" not in json.dumps(
        [r.message for r in caplog.records], ensure_ascii=False)
