from __future__ import annotations

import types

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import analysis as analysis_api


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.include_router(analysis_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    return TestClient(app), tmp_path


def _valid_body():
    return {
        "label": "测试菜单",
        "icon": "chart",
        "data_source": "enriched",
        "template": "table",
    }


def _fake_request(app):
    """`_path()`/`_base_dir()` 只用到 `request.app.state`, 不需要真实 Request。"""
    return types.SimpleNamespace(app=app)


def test_delete_cannot_traverse_outside_menus_dir(client):

    c, tmp_path = client
    (tmp_path / "analysis_menus").mkdir(parents=True)
    victim = tmp_path / "victim.json"
    victim.write_text('{"important": true}', encoding="utf-8")

    with pytest.raises(HTTPException) as exc_info:
        analysis_api.delete_menu(_fake_request(c.app), "../victim")
    assert exc_info.value.status_code == 400, "必须是校验拒绝的 400, 不能是巧合的 404"

    assert victim.exists(), f"穿越删除成功, {victim} 被删掉了"


def test_upsert_cannot_write_outside_menus_dir(client):
    c, tmp_path = client
    (tmp_path / "analysis_menus").mkdir(parents=True)

    with pytest.raises(HTTPException) as exc_info:
        analysis_api.upsert_menu(
            _fake_request(c.app), "../pwned",
            analysis_api.UpsertAnalysisMenu(**_valid_body()),
        )
    assert exc_info.value.status_code == 400

    assert not (tmp_path / "pwned.json").exists(), "越界写成功了"


def test_delete_rejects_dotdot_menu_id_via_http(client):
    c, _ = client
    r = c.delete("/api/analysis-menus/..")
    assert r.status_code in (400, 404), r.text


@pytest.mark.parametrize("bad_id", ["a b", "a*b", "评论"])
def test_upsert_rejects_bad_menu_id_via_http(client, bad_id):
    '这几个值不含 `/`、不会被 URL 语义特殊处理, 会作为字面量 menu_id 真正到达'
    c, tmp_path = client
    r = c.post(f"/api/analysis-menus/{bad_id}", json=_valid_body())
    assert r.status_code == 400, r.text
    assert not any(tmp_path.rglob("*.json")), "非法 id 不该有任何文件落盘"


def test_normal_menu_crud_roundtrips(client):
    c, _ = client
    r = c.post("/api/analysis-menus/concept_rank", json=_valid_body())
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "concept_rank"

    r = c.get("/api/analysis-menus/concept_rank")
    assert r.status_code == 200
    assert r.json()["label"] == "测试菜单"

    r = c.delete("/api/analysis-menus/concept_rank")
    assert r.status_code == 200
    assert r.json()["status"] == "deleted"

    r = c.get("/api/analysis-menus/concept_rank")
    assert r.status_code == 404
