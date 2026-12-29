'迁移 staging + 原子切换回归(评审R5 #7): 旧版 tar 直接展开进 live 数据目录, 中断/取消'
from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from app.api.remote import _migrate_extract_and_swap


def _make_tar(path: Path, files: dict[str, bytes]) -> None:
    """构造 data/<rel> 结构的 tar.gz。"""
    with tarfile.open(path, "w:gz") as tar:
        for rel, content in files.items():
            info = tarfile.TarInfo(name=f"data/{rel}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))


def test_swap_replaces_parts_atomically(tmp_path):
    dd = tmp_path / "data"
    (dd / "news").mkdir(parents=True)
    (dd / "news" / "old.txt").write_text("OLD")
    (dd / "keep").mkdir()
    (dd / "keep" / "mine.txt").write_text("KEEP")

    tar = tmp_path / "mig.tar.gz"
    _make_tar(tar, {"news/new.txt": b"NEW", "models/m1.json": b"{}"})
    res = _migrate_extract_and_swap(str(tar), str(dd))

    assert set(res["parts"]) == {"news", "models"}
    assert (dd / "news" / "new.txt").read_text() == "NEW"
    assert not (dd / "news" / "old.txt").exists()
    assert (dd / "models" / "m1.json").exists()
    assert (dd / "keep" / "mine.txt").read_text() == "KEEP"
    assert not (dd / ".migrate_staging").exists()
    assert not list(dd.glob("*.migbak"))


def test_cancel_before_swap_leaves_live_untouched(tmp_path):
    dd = tmp_path / "data"
    (dd / "news").mkdir(parents=True)
    (dd / "news" / "old.txt").write_text("OLD")

    tar = tmp_path / "mig.tar.gz"
    _make_tar(tar, {"news/new.txt": b"NEW"})

    with pytest.raises(RuntimeError, match="取消"):
        _migrate_extract_and_swap(str(tar), str(dd), cancelled=lambda: True)


    assert (dd / "news" / "old.txt").read_text() == "OLD"
    assert not (dd / "news" / "new.txt").exists()
    assert not (dd / ".migrate_staging").exists()


def test_rejects_path_escape(tmp_path):
    dd = tmp_path / "data"
    dd.mkdir(parents=True)
    tar = tmp_path / "evil.tar.gz"

    _make_tar(tar, {"../escape.txt": b"X", "news/ok.txt": b"OK"})
    res = _migrate_extract_and_swap(str(tar), str(dd))
    assert "news" in res["parts"]
    assert not (tmp_path / "escape.txt").exists()


def test_partial_swap_failure_rolls_back_all(tmp_path, monkeypatch):
    """评审R6 #6: 多 part 切换中途失败 → 逆序恢复全部已切换 part, 不留新旧混合。"""
    import os as _os

    from app.api import remote
    dd = tmp_path / "data"
    (dd / "aaa").mkdir(parents=True)
    (dd / "aaa" / "f.txt").write_text("OLD_A")
    (dd / "zzz").mkdir()
    (dd / "zzz" / "f.txt").write_text("OLD_Z")

    tar = tmp_path / "mig.tar.gz"
    _make_tar(tar, {"aaa/f.txt": b"NEW_A", "zzz/f.txt": b"NEW_Z"})


    real_replace = _os.replace
    calls = {"n": 0}
    def _flaky_replace(src, dst):

        s = str(src)
        if ".migrate_staging" in s and s.endswith(_os.sep + "zzz"):
            raise OSError("模拟切换失败")
        return real_replace(src, dst)
    monkeypatch.setattr(_os, "replace", _flaky_replace)

    with pytest.raises(OSError):
        remote._migrate_extract_and_swap(str(tar), str(dd))


    assert (dd / "aaa" / "f.txt").read_text() == "OLD_A", "已切换的 aaa 未回滚=新旧混合"
    assert (dd / "zzz" / "f.txt").read_text() == "OLD_Z"
    assert not list(dd.glob("*.migbak")), "回滚后不留 migbak"
