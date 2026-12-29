from __future__ import annotations

from app.services import ai_cache


def test_get_entry_cannot_traverse(tmp_path):

    data_dir = tmp_path / "data"
    (data_dir / "ai_cache").mkdir(parents=True)
    outside = tmp_path / "secret_area"
    outside.mkdir(parents=True)
    (outside / "leak.json").write_text('{"content": "不该被读到"}', encoding="utf-8")

    assert ai_cache.get_entry(data_dir, "../secret_area/leak") is None


def test_delete_cannot_traverse(tmp_path):
    data_dir = tmp_path / "data"
    (data_dir / "ai_cache").mkdir(parents=True)
    outside = tmp_path / "secret_area"
    outside.mkdir(parents=True)
    victim = outside / "important.json"
    victim.write_text('{"important": true}', encoding="utf-8")

    result = ai_cache.delete(data_dir, "../secret_area/important")

    assert result is False, "越界删除竟然报告成功了"
    assert victim.exists(), f"穿越删除成功, {victim} 被删掉了"


def test_get_entry_rejects_non_hex_key(tmp_path):
    """key 恒为 32 位 md5 十六进制摘要——大写/超长/带特殊字符的 key 一律非法。"""
    data_dir = tmp_path / "data"
    assert ai_cache.get_entry(data_dir, "not-a-valid-key") is None
    assert ai_cache.get_entry(data_dir, "A" * 32) is None
    assert ai_cache.get_entry(data_dir, "a" * 33) is None


def test_put_get_delete_roundtrip_via_real_key(tmp_path):
    data_dir = tmp_path / "data"
    model, messages = "deepseek-chat", [{"role": "user", "content": "hi"}]

    ai_cache.put(data_dir, model, messages, "结果内容", function="test", purpose="unit-test")
    assert ai_cache.get(data_dir, model, messages) == "结果内容"

    key = ai_cache._key(model, messages)
    entry = ai_cache.get_entry(data_dir, key)
    assert entry is not None and entry["content"] == "结果内容"

    assert ai_cache.delete(data_dir, key) is True
    assert ai_cache.get_entry(data_dir, key) is None
    assert ai_cache.get(data_dir, model, messages) is None


def test_list_entries_and_stats_unaffected(tmp_path):
    data_dir = tmp_path / "data"
    ai_cache.put(data_dir, "m", [{"role": "user", "content": "a"}], "c1")
    ai_cache.put(data_dir, "m", [{"role": "user", "content": "b"}], "c2")

    assert ai_cache.stats(data_dir) == {"entries": 2}
    items = ai_cache.list_entries(data_dir)
    assert len(items) == 2
    assert ai_cache.clear(data_dir) == 2
    assert ai_cache.stats(data_dir) == {"entries": 0}
