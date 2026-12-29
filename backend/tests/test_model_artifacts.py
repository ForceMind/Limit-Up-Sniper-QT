'模型外部产物打包'
from __future__ import annotations

import hashlib

import pytest

from app.services import model_artifacts as ma
from app.services.quant_models import Genome, ModelMetrics, QuantModel

WEIGHTS = "bar_nn_weights.npz"


def _model(mid="m_nn", kind=None, engine=None):
    params = {}
    if kind:
        params["model_kind"] = kind
    if engine:
        params["engine"] = engine
    return QuantModel(id=mid, name=mid, source="test",
                      genome=Genome(strategy_id="s", params=params),
                      metrics=ModelMetrics(), initial_capital=100_000.0)


def _put(tmp_path, content=b"\x93NUMPY-fake-weights"):
    p = tmp_path / WEIGHTS
    p.write_bytes(content)
    return hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize("kw", [
    {"kind": "bar_nn_portfolio"},
    {"engine": "external_rebalance"},
])
def test_nn_model_declares_weights(kw):
    assert ma.required_artifacts(_model(**kw)) == (WEIGHTS,)


def test_other_models_need_nothing():
    """进化/基座/GBDT 的参数本身就是模型(GBDT 的树存在 genome.params 里)。"""
    assert ma.required_artifacts(_model(kind="gbdt")) == ()
    assert ma.required_artifacts(_model()) == ()


def test_collect_without_content_is_light(tmp_path):
    """默认不内嵌: export_all_models 会导 200+ 模型, 无条件塞权重会变几十MB。"""
    sha = _put(tmp_path)
    b = ma.collect(tmp_path, [_model(kind="bar_nn_portfolio")])
    assert b[WEIGHTS]["found"] is True and b[WEIGHTS]["sha256"] == sha
    assert "b64" not in b[WEIGHTS], "默认不该内嵌内容"


def test_collect_dedups_shared_artifact(tmp_path):
    """多个 NN 模型共享同一份权重, 只能打包一次。"""
    _put(tmp_path)
    models = [_model(f"m{i}", kind="bar_nn_portfolio") for i in range(5)]
    b = ma.collect(tmp_path, models, include_content=True)
    assert list(b) == [WEIGHTS]


def test_roundtrip_restores_real_bytes(tmp_path):
    '导出→导入必须还原出**逐字节相同**的权重, 否则备份没意义'
    from app.services import artifact_store
    content = b"weights-v1-" + bytes(range(256))
    sha = _put(tmp_path, content)
    bundle = ma.collect(tmp_path, [_model(kind="bar_nn_portfolio")], include_content=True)

    dest = tmp_path / "restored"
    dest.mkdir()
    r = ma.restore(dest, bundle)
    assert r["written"] == [WEIGHTS] and not r["errors"]
    assert r["digests"][WEIGHTS] == sha
    assert artifact_store.read(dest, sha) == content


def test_restore_is_idempotent(tmp_path):
    """内容已在产物库里 → 跳过, 不重复写(幂等判据是**内容**, 不是文件名)。"""
    _put(tmp_path)
    bundle = ma.collect(tmp_path, [_model(kind="bar_nn_portfolio")], include_content=True)
    first = ma.restore(tmp_path, bundle)
    assert first["written"] == [WEIGHTS]
    second = ma.restore(tmp_path, bundle)
    assert second["skipped"] == [WEIGHTS] and not second["written"]

    assert second["digests"] == first["digests"]


def test_collect_carries_two_variants_when_models_differ(tmp_path):
    """并存的两份权重必须**都能**被备份带走 —— 只带一份等于备份丢了一个模型。"""
    from app.services import artifact_store
    a, b = b"weights-A", b"weights-B"
    m1, m2 = _model("m1", kind="bar_nn_portfolio"), _model("m2", kind="bar_nn_portfolio")
    m1.artifact_digests = {WEIGHTS: artifact_store.put(tmp_path, a)}
    m2.artifact_digests = {WEIGHTS: artifact_store.put(tmp_path, b)}

    bundle = ma.collect(tmp_path, [m1, m2], include_content=True)
    dest = tmp_path / "restored"
    r = ma.restore(dest, bundle)

    assert sorted(r["digests"]) == [WEIGHTS]
    assert artifact_store.read(dest, m1.artifact_digests[WEIGHTS]) == a
    assert artifact_store.read(dest, m2.artifact_digests[WEIGHTS]) == b


def test_restore_refuses_on_hash_mismatch(tmp_path):
    """内容被篡改/传输损坏时**不覆盖**本地文件 —— 由人判断哪份是对的。"""
    _put(tmp_path, b"good-weights")
    bundle = ma.collect(tmp_path, [_model(kind="bar_nn_portfolio")], include_content=True)
    bundle[WEIGHTS]["sha256"] = "0" * 64
    dest = tmp_path / "d2"
    dest.mkdir()
    r = ma.restore(dest, bundle)
    assert not r["written"] and any("sha256" in e for e in r["errors"])
    assert not (dest / WEIGHTS).exists(), "校验失败却还是写了"


def test_missing_artifact_is_reported_not_silent(tmp_path):
    """核心诉求: 不完整的备份必须**自己说出来**, 而不是静默产出一个空壳。"""
    m = _model(kind="bar_nn_portfolio")
    d = ma.describe(tmp_path, m)
    assert d and d[0]["found"] is False

    b = ma.collect(tmp_path, [m], include_content=True)
    assert b[WEIGHTS]["found"] is False and "b64" not in b[WEIGHTS]

    c = ma.completeness(tmp_path, [m])
    assert c["complete"] is False and c["incomplete_models"] == {"m_nn": [WEIGHTS]}


def test_completeness_ok_when_present(tmp_path):
    _put(tmp_path)
    c = ma.completeness(tmp_path, [_model(kind="bar_nn_portfolio"), _model("m2")])
    assert c["complete"] is True and c["incomplete_models"] == {}


def test_export_endpoints_surface_artifacts():
    '守卫: 两个导出 task 都必须带上产物信息, 否则又会产出静默空壳备份'
    from pathlib import Path as _P
    pkg = _P(__file__).resolve().parent.parent / "app" / "api" / "remote"
    src = "\n".join(f.read_text(encoding="utf-8") for f in sorted(pkg.rglob("*.py")))
    for token in ("model_artifacts", "artifacts_complete", "include_artifacts",
                  "incomplete_models"):
        assert token in src, f"remote 包缺 {token} —— 导出/导入未接入产物打包"
