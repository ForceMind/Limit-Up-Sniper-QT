"""Two node transfer with local snapshots and synthetic data only."""

from __future__ import annotations

import contextlib
import io
import os
import sqlite3
import tarfile
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import remote
from app.services import qt_transfer as qt

CTX = SimpleNamespace(task_id="0000000000", progress=lambda *a, **k: None)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    source = tmp_path / "old"
    target = tmp_path / "new"
    root = tmp_path / "transfer"
    root.mkdir()
    monkeypatch.setattr(qt, "ROOT", root)
    monkeypatch.setattr(qt, "mounted", lambda: True)
    monkeypatch.setattr(qt, "check_space", lambda *a: None)
    monkeypatch.setenv("REMOTE_API_KEY", "unit")
    for tree in (source, target):
        (tree / "user_data").mkdir(parents=True)
        (tree / "user_data/auth.json").write_text(tree.name)
        (tree / ".remote-update-result").write_text(tree.name)
        (tree / ".env").write_text(tree.name)
    (source / "models").mkdir()
    (source / "models/m.json").write_text("{}")
    (target / "mine").write_text("local")
    app = FastAPI()
    app.include_router(remote.router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=source))
    client = TestClient(app)
    return source, target, root, client


def test_readonly_and_auth(pair):
    source, _, _, c = pair
    route = "/api/remote/transfer"
    assert c.get(route).status_code == 401
    assert c.post("/api/remote/migrate_pull", json={"operation": "apply"}).status_code == 401
    c.headers["X-API-Key"] = "unit"
    r = c.get(route).json()
    assert r["mounted"] and r["data"]["files"] == 2
    assert r["t2"]["benchmark_seconds"] is None and not r["t2"]["opening_0935_verified"]
    assert "auth.json" not in str(r)
    response = c.post("/api/remote/migrate_pull", json={"operation": "apply"})
    assert response.status_code == 400
    assert not (source / ".remote-update-trigger").exists()
    assert c.get(route + "?job=../x").status_code == 404
    assert (
        c.post(
            "/api/remote/migrate_pull", json={"operation": "unknown", "confirm": "unknown"}
        ).status_code
        == 400
    )


def test_snapshot_direct_pull_switch_and_rollback(pair, monkeypatch):
    old, new, root, c = pair
    with contextlib.closing(sqlite3.connect(old / "control.sqlite3")) as db:
        db.execute("pragma journal_mode=wal")
        db.execute("create table test as select 42 n")
        db.commit()
        src = qt.snapshot(old, "export", CTX)
    recovery = qt.snapshot(new, "recovery", CTX)
    c.headers["X-API-Key"] = "unit"
    url = "/api/remote/transfer/export/"
    assert c.get(url + recovery["id"], headers={"Range": "bytes=0-1"}).status_code == 404
    assert c.get(url + src["id"]).status_code == 416
    assert c.get(url + src["id"], headers={"Range": "bytes=0-1"}).status_code == 206

    def serve(req):
        assert req.headers["X-API-Key"] == "unit"
        r = c.get(req.url.path, headers={"Range": req.headers["Range"]})
        return httpx.Response(r.status_code, headers=r.headers, stream=httpx.ByteStream(r.content))

    real = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(serve), **kw)
    )
    monkeypatch.setattr(qt, "source_address", lambda _: "https://unit.test")
    args = dict(src, source_url="https://unit.test", source_key="unit", recovery=recovery["id"])
    with pytest.raises(ValueError, match="hash_mismatch"):
        qt.stage(new, dict(args, sha256="0" * 64), CTX)
    assert not (new / qt.STAGE).exists()
    qt.stage(new, args, CTX)
    assert (new / "mine").exists() and not (new / "models").exists()
    assert "source_key" not in (root / "switch.json").read_text()
    with pytest.raises(ValueError, match="state_mismatch"):
        qt.queue_switch(new, "apply", src["id"], "bad")
    qt.queue_switch(new, "apply", src["id"], src["sha256"])
    trigger = new / ".remote-update-trigger"
    assert trigger.read_text().strip() == "qt-migration-restart-v1"
    trigger.unlink()

    replace = os.replace

    def interrupt(a, b):
        if hasattr(a, "parent") and a.parent.name == qt.STAGE and a.name == "user_data":
            raise OSError("interrupted")
        replace(a, b)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            qt.activate(new)
    qt.activate(new)
    qt.activate(new)
    assert qt.read_state()["state"] == "applied"
    assert (new / "user_data/auth.json").read_text() == "old"
    assert (new / ".env").read_text() == "new"
    assert (new / ".remote-update-result").read_text() == "new"
    assert not (new / "mine").exists()
    with contextlib.closing(sqlite3.connect(new / "control.sqlite3")) as db:
        assert db.execute("select n from test").fetchone() == (42,)
    qt.queue_switch(new, "rollback", src["id"], src["sha256"])
    trigger.unlink()
    qt.activate(new)
    assert qt.read_state()["state"] == "rolled_back"
    assert (new / "mine").read_text() == "local"
    assert not (new / "models").exists()
    assert (new / "user_data/auth.json").read_text() == "new"
    assert qt.metadata(recovery["id"]) == recovery


@pytest.mark.parametrize(
    "name",
    [
        "data/../foo",
        "/data/a",
        "data/.remote-update-trigger",
        "data/.env",
        "data/.qt-previous/x",
        "data/u\\foo",
    ],
)
def test_unsafe_name(name):
    with pytest.raises(ValueError):
        qt.safe_name(name)


@pytest.mark.parametrize(
    "url",
    ["http://example.org", "https://127.0.0.1", "https://x@y.test", "https://example.org/unsafe"],
)
def test_untrusted_origin(url):
    with pytest.raises(ValueError):
        qt.source_address(url)


def test_space_guard(tmp_path):
    with pytest.raises(ValueError, match="insufficient_space"):
        qt.check_space(tmp_path, 2**63)


def test_reject_links_and_duplicates(tmp_path):
    path = tmp_path / "fake.tgz"
    for link in (False, True):
        with tarfile.open(path, "w:gz") as tar:
            for _ in range(2):
                m = tarfile.TarInfo("data/user_data/auth.json")
                if link:
                    m.type = tarfile.SYMTYPE
                    m.linkname = "/outside"
                tar.addfile(m, io.BytesIO())
        with pytest.raises(ValueError, match="unsafe_entry"):
            qt.unpack(path)
