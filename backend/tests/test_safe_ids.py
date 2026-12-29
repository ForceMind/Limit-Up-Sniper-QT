'safe_ids'
from __future__ import annotations

import os

import pytest

from app.services.safe_ids import (
    DEFAULT_ID_RE,
    UnsafeEntityId,
    safe_entity_dir,
    safe_entity_file,
    safe_entity_path,
)


@pytest.mark.parametrize("bad_id", [
    "../../pwned",
    "../evil",
    "..",
    "sub/dir",
    "a" * 81,
    "",
    "evil*id",
    "evil;id",
    "评论",
    "ok\n",
])
def test_safe_entity_file_rejects_bad_id(tmp_path, bad_id):
    with pytest.raises(UnsafeEntityId):
        safe_entity_file(tmp_path, bad_id)


@pytest.mark.parametrize("bad_id", [
    "../../pwned", "../evil", "sub/dir", "", "评论", "ok\n",
])
def test_safe_entity_dir_rejects_bad_id(tmp_path, bad_id):
    with pytest.raises(UnsafeEntityId):
        safe_entity_dir(tmp_path, bad_id)


def test_safe_entity_path_rejects_bad_id_before_calling_build(tmp_path):
    """格式校验必须先于 build() 执行 —— build 不应该拿到非法 id。"""
    called = []

    def build(k: str) -> str:
        called.append(k)
        return f"{k[:2]}/{k}.json"

    with pytest.raises(UnsafeEntityId):
        safe_entity_path(tmp_path, "../../etc/passwd", build)
    assert called == [], "非法 id 不该被传进 build() 里"


def test_absolute_path_as_id_is_rejected_by_format_first(tmp_path):
    """`base_dir / "<绝对路径>"` 在 pathlib 里直接等于那个绝对路径 —— 但绝对路径
    本身含 `/`, 会先被格式白名单挡掉, 用不到越界检查那一层也是安全的。"""
    victim = tmp_path.parent / "abs_pwned.json"
    with pytest.raises(UnsafeEntityId):
        safe_entity_file(tmp_path, str(victim.with_suffix("")))
    assert not victim.exists()


def test_contained_path_accepted(tmp_path):
    p = safe_entity_file(tmp_path, "good_id-1")
    assert p == tmp_path / "good_id-1.json"


def test_dir_shape_accepted(tmp_path):
    p = safe_entity_dir(tmp_path, "cfg_1")
    assert p == tmp_path / "cfg_1"


def test_symlink_escape_is_rejected(tmp_path):
    """字符集合法, 但 base_dir 内的子目录是指向外部的符号链接 —— 格式正则挡不住这个,
    必须靠 resolve() 之后的越界检查。"""
    outside = tmp_path.parent / "outside_secret"
    outside.mkdir()
    (outside / "config.json").write_text("{}", encoding="utf-8")

    base = tmp_path / "store_root"
    base.mkdir()
    link_id = "escape_link"
    try:
        os.symlink(outside, base / link_id, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise

        import _winapi
        _winapi.CreateJunction(str(outside), str(base / link_id))
        assert (base / link_id).resolve() == outside.resolve()

    with pytest.raises(UnsafeEntityId):
        safe_entity_dir(base, link_id)


def test_default_id_re_shape():
    """回归守卫: 默认正则的形状(字母/数字/下划线/连字符, 1~80 位) —— 与
    ModelStore._MODEL_ID_RE / nn_registry._ID_RE 的实际接受集合一致。"""
    assert DEFAULT_ID_RE.fullmatch("m_demo_1")
    assert DEFAULT_ID_RE.fullmatch("seed-model-1")
    assert DEFAULT_ID_RE.fullmatch("A" * 80)
    assert not DEFAULT_ID_RE.fullmatch("A" * 81)
    assert not DEFAULT_ID_RE.fullmatch("")


@pytest.mark.parametrize("good_id", ["cfg_1", "seed-model-1", "A" * 80, "m_demo_1"])
def test_normal_ids_roundtrip(tmp_path, good_id):
    p = safe_entity_file(tmp_path, good_id, suffix=".txt")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("ok", encoding="utf-8")
    assert p.read_text(encoding="utf-8") == "ok"
