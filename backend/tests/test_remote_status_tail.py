from __future__ import annotations

import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote as remote_api

_KEY = "test-remote-key"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path), db=None)
    return types.SimpleNamespace(client=TestClient(app), dd=tmp_path)


def _status(env):
    return env.client.get("/api/remote/status", headers={"X-API-Key": _KEY})


def test_short_result_returned_verbatim(env):
    (env.dd / ".remote-update-result").write_text("=== 开始 ===\n完成\n", encoding="utf-8")
    body = _status(env).json()
    assert body["last_result"] == "=== 开始 ===\n完成\n"


def test_long_result_keeps_both_head_and_tail(env):

    head_marker = "=== 2026-08-03 22:24:02 远程更新开始 ==="
    middle = "docker compose pull 拉镜像层...\n" * 500
    tail_marker = "!! 部署失败: version=0.1.100(目标0.1.318) 未达标。"
    full = f"{head_marker}\n{middle}{tail_marker}\n"
    assert len(full) > 3000
    (env.dd / ".remote-update-result").write_text(full, encoding="utf-8")

    body = _status(env).json()
    result = body["last_result"]
    assert head_marker in result, "头部上下文(部署从哪开始)不该丢"
    assert tail_marker in result, "尾部结论(部署成败)是这次要修的重点, 不能丢"
    assert "省略中间" in result


def test_no_result_file_returns_empty_string(env):
    body = _status(env).json()
    assert body["last_result"] == ""


def test_pending_reflects_trigger_file(env):
    assert _status(env).json()["pending"] is False
    (env.dd / ".remote-update-trigger").write_text("123", encoding="utf-8")
    assert _status(env).json()["pending"] is True
