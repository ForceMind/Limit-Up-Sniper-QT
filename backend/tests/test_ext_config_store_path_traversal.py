from __future__ import annotations

import pytest

from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField
from app.services.safe_ids import UnsafeEntityId


def _cfg(cid: str) -> ExtConfig:
    return ExtConfig(id=cid, label=cid, mode="snapshot", fields=[ExtField("f1")])


def test_delete_cannot_traverse_outside_store_root(tmp_path):
    '确切复现报告里的 repro: 越界目录必须原样保留, 不能被删掉'
    data_dir = tmp_path / "data"
    (data_dir / "ext_data").mkdir(parents=True)
    victim = data_dir / "victim"
    victim.mkdir(parents=True)
    (victim / "config.json").write_text('{"important": true}', encoding="utf-8")

    store = ExtConfigStore(data_dir)
    result = store.delete("../victim")

    assert result is False, "越界删除竟然报告成功了"
    assert victim.exists(), f"穿越删除成功, {victim} 被删掉了"
    assert (victim / "config.json").exists()


def test_delete_rejects_absolute_path_id(tmp_path):
    data_dir = tmp_path / "data"
    victim_dir = tmp_path / "elsewhere"
    victim_dir.mkdir()
    (victim_dir / "config.json").write_text("{}", encoding="utf-8")

    store = ExtConfigStore(data_dir)
    assert store.delete(str(victim_dir)) is False
    assert victim_dir.exists()


def test_get_cannot_traverse(tmp_path):
    data_dir = tmp_path / "data"
    (data_dir / "ext_data").mkdir(parents=True)
    outside = data_dir / "secret_cfg"
    outside.mkdir(parents=True)
    (outside / "config.json").write_text(
        '{"id": "secret_cfg", "label": "不该被读到", "mode": "snapshot", "fields": []}',
        encoding="utf-8",
    )

    store = ExtConfigStore(data_dir)
    assert store.get("../secret_cfg") is None, "穿越读成功了"
    assert store.get("") is None


@pytest.mark.parametrize("bad_id", ["../pwned", "../../etc/evil", "a/b", ""])
def test_upsert_rejects_bad_id(tmp_path, bad_id):
    data_dir = tmp_path / "data"
    store = ExtConfigStore(data_dir)
    with pytest.raises(UnsafeEntityId):
        store.upsert(_cfg(bad_id))

    assert not (tmp_path / "pwned" / "config.json").exists()
    assert not (tmp_path / "etc" / "evil" / "config.json").exists()


def test_update_pull_result_rejects_bad_id(tmp_path):
    data_dir = tmp_path / "data"
    store = ExtConfigStore(data_dir)
    with pytest.raises(UnsafeEntityId):
        store.update_pull_result("../pwned", last_status="ok")


def test_normal_config_id_roundtrips(tmp_path):
    data_dir = tmp_path / "data"
    store = ExtConfigStore(data_dir)
    store.upsert(_cfg("industry_rating"))

    got = store.get("industry_rating")
    assert got is not None and got.id == "industry_rating"

    assert store.delete("industry_rating") is True
    assert store.get("industry_rating") is None


@pytest.mark.parametrize("good_id", ["concept", "fund_flow_2026", "a"])
def test_various_legit_ids_roundtrip(tmp_path, good_id):
    store = ExtConfigStore(tmp_path / "data")
    store.upsert(_cfg(good_id))
    assert store.get(good_id) is not None
    assert store.delete(good_id) is True
