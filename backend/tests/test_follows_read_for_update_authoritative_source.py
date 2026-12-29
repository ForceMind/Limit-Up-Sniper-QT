from __future__ import annotations

import json

import pytest

from app.services import control_store as cs
from app.services import model_runner as mr


@pytest.fixture(autouse=True)
def _reset_conn():
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


@pytest.fixture
def prefs(monkeypatch):
    store: dict = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    return store


def _write_follows_file(tmp_path, data: dict) -> None:
    (tmp_path / "follows.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_unfollow_with_stale_shadow_does_not_drop_other_users(tmp_path, prefs):
    file_data = {
        "A": {"model_id": "m_x", "account_id": "user_A_m_x",
              "start_ledger_idx": 0, "consumed_ledger_idx": 3},
        "B": {"model_id": "m_x", "account_id": "user_B_m_x",
              "start_ledger_idx": 0, "consumed_ledger_idx": 5},
    }
    _write_follows_file(tmp_path, file_data)

    cs.shadow_follows(str(tmp_path), {"A": file_data["A"]})

    prefs["control_read_from_db"] = True
    assert cs.read_enabled(str(tmp_path)) is True

    mr.unfollow(str(tmp_path), "A")

    on_disk = json.loads((tmp_path / "follows.json").read_text(encoding="utf-8"))
    assert "B" in on_disk, "取消A的跟随不该把文件里独有、影子库因写失败没跟上的B也冲掉"
    assert on_disk["B"] == file_data["B"]
    assert "A" not in on_disk


def test_mutation_trusting_shadow_read_for_update_would_drop_other_users(tmp_path, prefs):
    """变异: 把 `load_follows_for_update` 打回本轮修复前的实现(JSON后端下直接复用
    `load_follows`, 会经过切读展示读) → 上面的场景必须重新丢失B, 证明测到了点子上。"""
    file_data = {
        "A": {"model_id": "m_x", "account_id": "user_A_m_x", "consumed_ledger_idx": 3},
        "B": {"model_id": "m_x", "account_id": "user_B_m_x", "consumed_ledger_idx": 5},
    }
    _write_follows_file(tmp_path, file_data)
    cs.shadow_follows(str(tmp_path), {"A": file_data["A"]})
    prefs["control_read_from_db"] = True

    def _pre_fix_load_follows_for_update(data_dir):
        return mr.load_follows(data_dir), 0

    orig = mr.load_follows_for_update
    try:
        mr.load_follows_for_update = _pre_fix_load_follows_for_update
        mr.unfollow(str(tmp_path), "A")
        on_disk = json.loads((tmp_path / "follows.json").read_text(encoding="utf-8"))
        assert "B" not in on_disk, (
            "还原的修复前实现必须复现'B被冲掉'的漏洞, 否则本用例没测到点子上")
    finally:
        mr.load_follows_for_update = orig


    _write_follows_file(tmp_path, file_data)
    cs.shadow_follows(str(tmp_path), {"A": file_data["A"]})
    mr.unfollow(str(tmp_path), "A")
    on_disk = json.loads((tmp_path / "follows.json").read_text(encoding="utf-8"))
    assert "B" in on_disk, "修复后应始终以文件为读-改-写权威读源"
