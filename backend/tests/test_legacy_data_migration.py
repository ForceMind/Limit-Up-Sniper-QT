'桌面版 legacy 数据目录迁移: 真正递归合并 + 同名冲突不静默丢数据(评审P1)'
from __future__ import annotations

import sys
from datetime import date

import polars as pl
import pytest

from app.datacore.repository import DataStore


@pytest.fixture
def frozen(monkeypatch):
    """让 _migrate_legacy_data_dir() 在开发环境也进入迁移分支(它靠 sys.frozen 判断)。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)


def test_legacy_migration_merges_recursively_without_nesting(tmp_path, frozen):
    """同名子目录场景: 应逐文件合并进已有目录, 不产生 kline_daily/kline_daily 这种嵌套。"""
    install_dir = tmp_path / "app"
    data_dir = install_dir / "data"
    legacy_dir = install_dir / "LegacyPanel_Data"


    legacy_part = legacy_dir / "kline_daily" / "date=2026-01-01" / "part.parquet"
    legacy_part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": ["600519"], "date": [date(2026, 1, 1)], "close": [10.0]}).write_parquet(legacy_part)


    (data_dir / "kline_daily").mkdir(parents=True, exist_ok=True)

    DataStore(data_dir)

    merged = data_dir / "kline_daily" / "date=2026-01-01" / "part.parquet"
    assert merged.exists(), "legacy 分区应被合并进新版同名目录"
    assert pl.read_parquet(merged)["symbol"].to_list() == ["600519"]


    assert not (data_dir / "kline_daily" / "kline_daily").exists(), (
        "不应把整个旧目录当子目录塞进同名新目录(kline_daily/kline_daily 嵌套)"
    )

    assert not legacy_dir.exists()


def test_legacy_migration_backs_up_same_name_file_instead_of_deleting(tmp_path, frozen):
    """同名文件冲突场景: 不应静默 unlink 旧文件, 而是备份保留 + 记录冲突。"""
    install_dir = tmp_path / "app"
    data_dir = install_dir / "data"
    legacy_dir = install_dir / "LegacyPanel_Data"

    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "registry.json").write_text("legacy-registry-content")

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "registry.json").write_text("new-registry-content")

    DataStore(data_dir)


    assert (data_dir / "registry.json").read_text() == "legacy-registry-content"

    backup = data_dir / "registry.json.legacy-conflict"
    assert backup.exists(), "同名文件冲突时旧内容应被备份保留, 而不是 unlink 静默删除"
    assert backup.read_text() == "new-registry-content"


def test_migrate_legacy_item_recurses_at_multiple_depths(tmp_path):
    """直接单测 _migrate_legacy_item: 多层嵌套目录也要逐文件合并到位, 而非整体嵌套,
    且 dest 侧已有的其他内容不能被覆盖/丢失。"""
    store = DataStore(tmp_path / "plain_data")


    src_root = tmp_path / "legacy_src" / "custom_area"
    dest_root = tmp_path / "plain_data" / "custom_area"

    (src_root / "sub").mkdir(parents=True, exist_ok=True)
    (src_root / "sub" / "2026.parquet").write_bytes(b"legacy-2026")


    dest_root.mkdir(parents=True, exist_ok=True)
    (dest_root / "keep.txt").write_text("already-here")

    store._migrate_legacy_item(src_root, dest_root)

    merged = dest_root / "sub" / "2026.parquet"
    assert merged.exists()
    assert merged.read_bytes() == b"legacy-2026"
    assert (dest_root / "keep.txt").read_text() == "already-here", "dest 侧原有内容不应被覆盖/丢失"
    assert not (dest_root / "custom_area").exists(), "不应把 custom_area 自己再嵌套进 custom_area/custom_area"
    assert not src_root.exists(), "搬空后的 legacy 子目录应被清理"


def test_backup_legacy_conflict_never_clobbers_existing_backup(tmp_path):
    """_backup_legacy_conflict 连续对同名冲突备份两次, 第二次不能覆盖第一次的备份。"""
    store = DataStore(tmp_path / "plain_data")

    p = tmp_path / "plain_data" / "dup.json"
    p.write_text("first-content")
    store._backup_legacy_conflict(p)
    first_backup = tmp_path / "plain_data" / "dup.json.legacy-conflict"
    assert first_backup.read_text() == "first-content"


    p.write_text("second-content")
    store._backup_legacy_conflict(p)


    assert first_backup.read_text() == "first-content"

    siblings = list((tmp_path / "plain_data").glob("dup.json.legacy-conflict*"))
    assert len(siblings) == 2, siblings
    contents = {s.read_text() for s in siblings}
    assert contents == {"first-content", "second-content"}
