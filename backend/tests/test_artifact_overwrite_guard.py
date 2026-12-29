from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import artifact_store
from app.services import model_artifacts as ma
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

WEIGHTS = "bar_nn_weights.npz"
LIVE = b"\x93NUMPY-live-weights"
OTHER = b"IMPORTED-UNRELATED-WEIGHTS"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _bundle(raw: bytes, name: str = WEIGHTS) -> dict:
    return {name: {"found": True, "bytes": len(raw), "sha256": _sha(raw),
                   "b64": base64.b64encode(raw).decode("ascii")}}


def _data_dir(tmp_path, weights: bytes | None = LIVE):

    dd = tmp_path / "data"
    dd.mkdir(exist_ok=True)
    if weights is not None:
        artifact_store.put(dd, weights)
    return dd


def test_different_content_coexists_instead_of_overwriting(tmp_path):
    '核心: 内容不同不再是"冲突", 而是**并存**'
    dd = _data_dir(tmp_path)

    r = ma.restore(dd, _bundle(OTHER))

    assert artifact_store.read(dd, _sha(LIVE)) == LIVE, "线上权重被动了"
    assert artifact_store.read(dd, _sha(OTHER)) == OTHER
    assert r["written"] == [WEIGHTS] and not r["errors"]
    assert sorted(artifact_store.list_digests(dd)) == sorted([_sha(LIVE), _sha(OTHER)])


def test_import_never_writes_the_global_mutable_file(tmp_path):
    """那个全局可变文件已降级为**存量回落的只读遗物**, 导入路径一律不碰它。"""
    dd = tmp_path / "data"
    dd.mkdir()
    (dd / WEIGHTS).write_bytes(LIVE)

    ma.restore(dd, _bundle(OTHER))

    assert (dd / WEIGHTS).read_bytes() == LIVE


def test_same_content_is_idempotent(tmp_path):
    """内容相同 → 同一个 digest → 同一个文件, 跳过不重复写。"""
    dd = _data_dir(tmp_path)

    r = ma.restore(dd, _bundle(LIVE))

    assert r["skipped"] == [WEIGHTS] and not r["written"] and not r["errors"]
    assert artifact_store.list_digests(dd) == [_sha(LIVE)]


def test_new_artifact_still_written(tmp_path):
    """回归守卫: 库里空的时候照常入库(别修成谁都进不来)。"""
    dd = _data_dir(tmp_path, weights=None)

    r = ma.restore(dd, _bundle(OTHER))

    assert r["written"] == [WEIGHTS] and not r["errors"]
    assert artifact_store.read(dd, _sha(OTHER)) == OTHER


def test_undeclared_name_still_errors(tmp_path):

    dd = _data_dir(tmp_path, weights=None)
    (dd / "auth.json").write_text("{}", encoding="utf-8")

    r = ma.restore(dd, _bundle(OTHER, name="auth.json"))

    assert (dd / "auth.json").read_text(encoding="utf-8") == "{}"
    assert not r["written"] and r["errors"], r


def test_one_bad_entry_writes_nothing(tmp_path):
    '整批语义: 同一个包里只要有一项校验不过, 合法的那项也不落盘'
    dd = _data_dir(tmp_path, weights=None)
    bundle = {**_bundle(OTHER), **_bundle(b"evil", name="auth.json")}

    r = ma.restore(dd, bundle)

    assert not artifact_store.list_digests(dd), f"有校验失败项时仍落了盘: {r}"
    assert not r["written"] and r["errors"]


def test_hash_mismatch_still_rejected(tmp_path):
    """内容被篡改/传输损坏 → 一个字节都不写(sha256 自洽校验没被 Phase A 削弱)。"""
    dd = _data_dir(tmp_path, weights=None)
    bundle = _bundle(OTHER)
    bundle[WEIGHTS]["sha256"] = "0" * 64

    r = ma.restore(dd, bundle)

    assert not r["written"] and any("sha256" in e for e in r["errors"])
    assert not artifact_store.list_digests(dd)


def _model(mid: str = "m_nn_test") -> QuantModel:
    return QuantModel(id=mid, name=mid, source="test",
                      genome=Genome(strategy_id="s", params={"model_kind": "bar_nn_portfolio"}),
                      metrics=ModelMetrics(), initial_capital=100_000.0)


def _run_import(monkeypatch, dd, body: dict) -> dict:

    from app.api import remote
    monkeypatch.setattr(remote, "_check", lambda *a, **k: None)
    req = SimpleNamespace(
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(
            repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(dd))),
            strategy_engine=None)))
    return remote.run_task(req, {"task": "import_native", **body})


def test_import_native_bad_model_writes_no_artifact(tmp_path, monkeypatch):
    """缺陷二: 模型验证失败时, 产物**一个字节都不能写**(原实现先写权重后验模型)。"""
    dd = _data_dir(tmp_path)
    body = {"models": [_model("../../pwned").to_json()], "artifacts": _bundle(OTHER)}

    with pytest.raises(HTTPException) as ei:
        _run_import(monkeypatch, dd, body)

    assert ei.value.status_code == 400
    assert artifact_store.list_digests(dd) == [_sha(LIVE)], "模型全失败, 产物却已入库"


def test_import_native_bad_artifact_rejects_whole_batch(tmp_path, monkeypatch):
    """产物校验不过 → 整批拒绝, 模型也不入库(别把模型和权重拆成两半)。"""
    dd = _data_dir(tmp_path)
    bad = _bundle(OTHER)
    bad[WEIGHTS]["sha256"] = "0" * 64
    body = {"models": [_model().to_json()], "artifacts": bad}

    with pytest.raises(HTTPException) as ei:
        _run_import(monkeypatch, dd, body)

    assert ei.value.status_code == 400
    assert artifact_store.list_digests(dd) == [_sha(LIVE)]
    assert ModelStore(str(dd)).get("m_nn_test") is None, "整批拒绝时模型不该入库"


def test_import_native_happy_path_binds_digest(tmp_path, monkeypatch):
    """正常导入: 产物入库 + 模型写上**自己那份**的 digest(否则又是跑不起来的空壳)。"""
    dd = _data_dir(tmp_path)
    body = {"models": [_model().to_json()], "artifacts": _bundle(OTHER)}

    r = _run_import(monkeypatch, dd, body)

    assert r["imported"] == 1 and not r["incomplete_models"]
    assert r["artifacts"]["written"] == [WEIGHTS]
    got = ModelStore(str(dd)).get("m_nn_test")
    assert got.artifact_digests == {WEIGHTS: _sha(OTHER)}
    assert artifact_store.read(dd, _sha(LIVE)) == LIVE
