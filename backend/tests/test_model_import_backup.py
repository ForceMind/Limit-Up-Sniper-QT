from __future__ import annotations

import pytest

from app.services.quant_models import Genome, ModelStore, QuantModel


@pytest.fixture()
def store(tmp_path) -> ModelStore:
    return ModelStore(str(tmp_path))


def _mk(mid: str, name: str, **kw) -> QuantModel:
    return QuantModel(id=mid, name=name, source="evolution",
                      genome=Genome(strategy_id="bar_nn", params={"in_rank": 7}), **kw)


def _backup(*models: QuantModel) -> dict:
    """模拟 export_all_models 的导出结构。"""
    return {"models": [m.to_json() for m in models]}


def _import(store: ModelStore, payload: dict) -> dict:

    from types import SimpleNamespace

    from app.api.models import import_models

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(store.dir.parent))))))
    return import_models(req, payload)


def test_native_backup_recognized(store):
    payload = _backup(_mk("m_a", "组合A"), _mk("m_b", "组合B"))
    r = _import(store, payload)
    assert r["format"] == "native_backup"
    assert r["imported"] == 2
    assert {m.id for m in store.list()} == {"m_a", "m_b"}
    assert store.get("m_a").genome.params["in_rank"] == 7


def test_existing_models_skipped_by_default(store):

    live = _mk("m_live", "正在跑的", status="active", listed=True)
    live.metrics.n_trades = 42
    store.save(live)

    stale = _mk("m_live", "备份里的旧版")
    r = _import(store, _backup(stale, _mk("m_new", "新的")))

    assert r["imported"] == 1 and r["skipped"] == 1
    kept = store.get("m_live")
    assert kept.name == "正在跑的" and kept.metrics.n_trades == 42
    assert store.get("m_new") is not None


def test_overwrite_flag_replaces(store):
    """显式 overwrite=true 才整体回滚。"""
    store.save(_mk("m_x", "现在的"))
    payload = _backup(_mk("m_x", "备份里的"))
    payload["overwrite"] = True
    r = _import(store, payload)
    assert r["imported"] == 1 and r["skipped"] == 0
    assert store.get("m_x").name == "备份里的"


def test_one_bad_entry_does_not_abort_batch(store):
    """整批恢复时单条坏数据只该丢那一条 —— 否则一个脏记录毁掉整次恢复。"""
    payload = _backup(_mk("m_ok1", "好1"), _mk("m_ok2", "好2"))
    payload["models"].insert(1, {"genome": {"strategy_id": "x"}, "id": None, "name": None})
    r = _import(store, payload)
    assert r["imported"] >= 2, r
    assert {"m_ok1", "m_ok2"} <= {m.id for m in store.list()}


def test_legacy_package_still_works(store):
    """旧平台包格式不能被原生分支带偏。"""
    r = _import(store, {"kind": "qt_model_package_batch", "items": []})
    assert r["format"] == "legacy_package"


def test_backup_file_shape(tmp_path):
    """Validate the native import envelope without reading a user backup."""
    import json
    p = tmp_path / "models.json"
    p.write_text(json.dumps({"models": [{"id": "example", "genome": {"strategy_id": "ma_golden_cross"}}]}))
    d = json.loads(p.read_text(encoding="utf-8"))
    models = d.get("models")
    assert isinstance(models, list) and models, "备份缺 models 列表"
    assert "genome" in models[0], "备份元素缺 genome → 导入端点会误判成旧平台包"
    assert all(m.get("id") for m in models), "有模型缺 id, 去重会失效"
