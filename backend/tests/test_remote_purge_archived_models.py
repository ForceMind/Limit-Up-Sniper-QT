from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api
from app.services.quant_models import Genome, ModelStore, QuantModel

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    app.state.strategy_engine = None
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _mk(dd, mid, *, status="archived", listed=False, sid="example_boll_breakout"):
    m = QuantModel(id=mid, name=f"模型{mid}", source="test", status=status, listed=listed,
                   genome=Genome(strategy_id=sid))
    return ModelStore(str(dd)).save(m)


def _post(env, **params):
    return env.client.post("/api/remote/task",
                           json={"task": "purge_archived_models", **params},
                           headers={"X-API-Key": _KEY})


def test_requires_api_key(env):
    res = env.client.post("/api/remote/task", json={"task": "purge_archived_models"})
    assert res.status_code in (401, 403)


def test_dry_run_is_the_default_and_deletes_nothing(env):
    _mk(env.dd, "m_arch1")
    _mk(env.dd, "m_arch2")
    body = _post(env).json()
    assert body["dry_run"] is True
    assert body["would_delete"] == 2

    assert len(ModelStore(str(env.dd)).list()) == 2


def test_dry_run_lists_what_would_be_deleted(env):
    _mk(env.dd, "m_arch1", sid="example_boll_breakout")
    _mk(env.dd, "m_arch2", sid="example_ma_golden_cross")
    body = _post(env).json()
    ids = {m["id"] for m in body["models"]}
    assert ids == {"m_arch1", "m_arch2"}
    assert body["by_strategy"] == {"example_boll_breakout": 1, "example_ma_golden_cross": 1}


def test_explicit_dry_run_false_actually_deletes(env):
    _mk(env.dd, "m_arch1")
    _mk(env.dd, "m_arch2")
    body = _post(env, dry_run=False).json()
    assert body["dry_run"] is False and body["deleted"] == 2
    assert ModelStore(str(env.dd)).list() == []


@pytest.mark.parametrize("falsy", ["false", "False", "0", "no"])
def test_dry_run_falsy_spellings_all_mean_really_delete(env, falsy):
    _mk(env.dd, "m_arch1")
    body = _post(env, dry_run=falsy).json()
    assert body["dry_run"] is False and body["deleted"] == 1


@pytest.mark.parametrize("truthy", ["true", "1", "yes", "", "随便什么别的字符串"])
def test_anything_not_explicitly_falsy_stays_dry(env, truthy):
    """安全侧默认: 只有明确说"不是预演"才真删, 传错值一律当预演处理。"""
    _mk(env.dd, "m_arch1")
    body = _post(env, dry_run=truthy).json()
    assert body["dry_run"] is True
    assert len(ModelStore(str(env.dd)).list()) == 1


def test_never_touches_active_or_listed_models(env):
    _mk(env.dd, "m_arch", status="archived", listed=False)
    _mk(env.dd, "m_active", status="active", listed=True)
    _mk(env.dd, "m_running", status="running", listed=False)
    _mk(env.dd, "m_candidate", status="candidate", listed=False)

    body = _post(env, dry_run=False).json()
    assert body["deleted"] == 1
    left = {m.id for m in ModelStore(str(env.dd)).list()}
    assert left == {"m_active", "m_running", "m_candidate"}, (
        f"删多了或删错了: 剩下 {left}")


def test_archived_but_still_listed_is_not_deleted(env):
    """状态是 archived 但 listed 旗标还是 True(脏数据) —— 保守起见不删,
    因为 listed 才是用户端可见性的真源, 删了会让用户端出现指向不存在模型的记录。"""
    _mk(env.dd, "m_weird", status="archived", listed=True)
    body = _post(env, dry_run=False).json()
    assert body["deleted"] == 0
    assert len(ModelStore(str(env.dd)).list()) == 1


def test_strategy_id_filter_narrows_the_target_set(env):
    _mk(env.dd, "m_low1", sid="example_boll_breakout")
    _mk(env.dd, "m_low2", sid="example_boll_breakout")
    _mk(env.dd, "m_high", sid="example_ma_golden_cross")

    body = _post(env, dry_run=False, strategy_id="example_boll_breakout").json()
    assert body["deleted"] == 2
    left = {m.id for m in ModelStore(str(env.dd)).list()}
    assert left == {"m_high"}


def test_empty_store_is_not_an_error(env):
    body = _post(env).json()
    assert body["would_delete"] == 0 and body["models"] == []
