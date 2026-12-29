'导入模型的路径穿越'
from __future__ import annotations

import hashlib

import pytest

from app.services import model_artifacts as ma
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

WEIGHTS = "bar_nn_weights.npz"
PAYLOAD = b"pwned-by-import"


def _bundle(name: str, raw: bytes = PAYLOAD) -> dict:
    """构造一个 sha256 自洽的导入包 —— 证明哈希校验对路径毫无约束力。"""
    import base64
    return {name: {"found": True, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                   "b64": base64.b64encode(raw).decode("ascii")}}


def _model(mid: str) -> QuantModel:
    return QuantModel(id=mid, name=mid, source="test",
                      genome=Genome(strategy_id="s", params={}),
                      metrics=ModelMetrics(), initial_capital=100_000.0)


def test_restore_rejects_parent_traversal_in_artifact_name(tmp_path):
    """`../` 穿越必须写不出去, 且**明确报错**(静默跳过等于骗人)。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    victim = tmp_path / "pwned.py"

    r = ma.restore(data_dir, _bundle("../pwned.py"))

    assert not victim.exists(), f"穿越成功, 写出了 {victim}"
    assert not r["written"]
    assert any("pwned" in e for e in r["errors"]), f"必须报出来而不是静默跳过: {r}"


def test_restore_rejects_absolute_artifact_name(tmp_path):
    """`Path(data_dir) / "<绝对路径>"` 直接等于那个绝对路径 —— 这条路连 `../` 都不用。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    victim = tmp_path / "elsewhere" / "evil.py"

    r = ma.restore(data_dir, _bundle(str(victim)))


    assert not victim.exists(), f"绝对路径穿越成功, 写出了 {victim}"
    assert not victim.parent.exists(), "不该替攻击者创建目录"
    assert not r["written"]
    assert r["errors"], f"必须报出来: {r}"


def test_restore_rejects_undeclared_artifact_name(tmp_path):
    """即便落在 data_dir 内, 没在 `_ARTIFACTS_BY_KIND` 声明过的名字也不放行。

    否则攻击者可以覆盖 data_dir 里任意运行时状态文件(auth.json/账户文件等)。
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    r = ma.restore(data_dir, _bundle("auth.json"))

    assert not (data_dir / "auth.json").exists()
    assert not r["written"] and r["errors"], f"必须报出来: {r}"


def test_restore_still_writes_declared_artifact(tmp_path):
    '回归守卫: 白名单内的真产物必须照常还原出**逐字节相同**的内容'
    from app.services import artifact_store
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    content = b"weights-v1-" + bytes(range(256))

    r = ma.restore(data_dir, _bundle(WEIGHTS, content))

    assert r["written"] == [WEIGHTS] and not r["errors"], r
    sha = hashlib.sha256(content).hexdigest()
    assert r["digests"] == {WEIGHTS: sha}
    assert artifact_store.read(data_dir, sha) == content
    assert not (data_dir / WEIGHTS).exists(), "导入不该再写那个全局可变文件"


@pytest.mark.parametrize("bad_id", [
    "../../pwned",
    "../evil",
    "sub/dir",
    "a" * 65,
    "",
    "m_bad*id",
    "模型",
    "m_ok\n",
])
def test_path_rejects_bad_model_id(tmp_path, bad_id):
    """`_path()` 是 ModelStore 里唯一构造路径的地方 —— 拦在这里, 新加的调用方
    什么都不做也会被拦住(只在 API 层加一道则拦不住 remote task 那条路)。"""
    store = ModelStore(str(tmp_path))
    with pytest.raises(ValueError):
        store._path(bad_id)


def test_save_refuses_traversal_model_id(tmp_path):
    """端到端: 带 `../../` 的 id 走 save 必须写不出去。"""
    store = ModelStore(str(tmp_path / "data"))
    victim = tmp_path / "pwned.json"

    with pytest.raises(ValueError):
        store.save(_model("../../pwned"))

    assert not victim.exists(), f"穿越成功, 写出了 {victim}"


def test_save_refuses_absolute_model_id(tmp_path):
    """绝对路径 id 同理 —— `self.dir / "<绝对路径>"` 会丢掉 self.dir。"""
    store = ModelStore(str(tmp_path / "data"))
    victim = tmp_path / "abs_pwned"

    with pytest.raises(ValueError):
        store.save(_model(str(victim)))

    assert not victim.with_suffix(".json").exists()


def test_get_and_delete_cannot_traverse(tmp_path):
    '读/删同样经 `_path()`'
    store = ModelStore(str(tmp_path / "data"))
    outside = tmp_path / "data" / "secret.json"
    outside.write_text('{"id": "secret", "name": "不该被读到"}', encoding="utf-8")

    assert store.get("../secret") is None, "穿越读成功了"
    assert store.delete("../secret") is False, "穿越删成功了"
    assert outside.exists(), "外部文件被删了"


    assert store.get("") is None


@pytest.mark.parametrize("good_id", [
    "m_demo_1",
    "m_demo_2",
    "seed-model-1",
    "A" * 64,
])
def test_normal_model_id_roundtrips(tmp_path, good_id):
    """回归守卫: 存量 22 个本地模型 + 206 个备份模型的 id 全是这个形状, 不能被误伤。"""
    store = ModelStore(str(tmp_path))
    store.save(_model(good_id))
    got = store.get(good_id)
    assert got is not None and got.id == good_id
    assert store.delete(good_id) is True
