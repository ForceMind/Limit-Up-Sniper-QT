from __future__ import annotations

import hashlib

import pytest

from app.services import artifact_store as store

A = b"\x93NUMPY-weights-A" + bytes(range(256))
B = b"\x93NUMPY-weights-B-totally-different"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_put_returns_content_digest(tmp_path):
    assert store.put(tmp_path, A) == _sha(A)
    assert store.read(tmp_path, _sha(A)) == A


def test_same_content_reuses_one_file(tmp_path):
    """内容相同 → 哈希相同 → 只有一份文件(权重 360KB, 200+ 模型不该各存一份)。"""
    s1 = store.put(tmp_path, A)
    s2 = store.put(tmp_path, A)
    assert s1 == s2
    assert len(store.list_digests(tmp_path)) == 1


def test_different_content_coexists(tmp_path):
    """核心诉求: 两份不同权重**并存**, 谁也不覆盖谁。"""
    sa, sb = store.put(tmp_path, A), store.put(tmp_path, B)
    assert sa != sb
    assert store.read(tmp_path, sa) == A and store.read(tmp_path, sb) == B
    assert sorted(store.list_digests(tmp_path)) == sorted([sa, sb])


def test_put_never_rewrites_existing_file(tmp_path):
    """幂等再入不能重写已有产物 —— 别的模型可能正在读它。"""
    sha = store.put(tmp_path, A)
    p = store.path_for(tmp_path, sha)
    mtime = p.stat().st_mtime_ns
    store.put(tmp_path, A)
    assert p.stat().st_mtime_ns == mtime, "已存在的产物被重写了"


@pytest.mark.parametrize("bad", [
    "../../auth.json", "..", "/etc/passwd", "abc", "", "0" * 63, "0" * 65,
    "G" * 64, "0" * 32 + "/" + "0" * 31, "A" * 64,
])
def test_path_for_rejects_non_digest(tmp_path, bad):

    with pytest.raises(ValueError):
        store.path_for(tmp_path, bad)


def test_exists_is_false_for_unknown_digest(tmp_path):
    assert store.exists(tmp_path, _sha(A)) is False
    store.put(tmp_path, A)
    assert store.exists(tmp_path, _sha(A)) is True


def test_read_missing_raises(tmp_path):
    """缺产物必须抛, 不能返回空字节 —— 空权重会被下游当成"有权重"。"""
    with pytest.raises(FileNotFoundError):
        store.read(tmp_path, _sha(A))


def test_artifacts_live_in_dedicated_subdir(tmp_path):
    """产物落在 data/artifacts/ 下, 不与运行时文件混在 data/ 根目录。"""
    sha = store.put(tmp_path, A)
    p = store.path_for(tmp_path, sha)
    assert p.parent == tmp_path / "artifacts"
    assert p.name.startswith(sha)


def test_scan_reports_sha_bytes_mtime(tmp_path):
    store.put(tmp_path, A)
    got = store.scan(tmp_path)
    assert [g["sha256"] for g in got] == [_sha(A)]
    assert got[0]["bytes"] == len(A) and got[0]["mtime"] > 0
    assert got[0]["mtime_cn"].startswith("20")


def test_scan_on_missing_dir_is_empty_not_error(tmp_path):
    assert store.scan(tmp_path) == []


def test_unreferenced_lists_only_the_orphans(tmp_path):
    sa, sb = store.put(tmp_path, A), store.put(tmp_path, B)
    got = store.unreferenced(tmp_path, {sa})
    assert [g["sha256"] for g in got] == [sb]

    assert store.unreferenced(tmp_path, {sa, sb}) == []

    assert store.exists(tmp_path, sa) and store.exists(tmp_path, sb)


def test_module_exposes_no_delete_function(tmp_path):
    """棘轮: 库里不许出现删除入口 —— 有函数就迟早有人调。"""
    for name in dir(store):
        assert not any(k in name for k in ("delete", "remove", "purge", "gc")), \
            f"artifact_store 出现了删除入口 {name}, 与模块头「不做自动 GC」冲突"
