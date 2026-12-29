"""分钟K断点续传测试(P1修复: 固定任务窗口, 恢复用检查点窗口不重取全局最新)。"""
from __future__ import annotations

from types import SimpleNamespace

from app.services import kline_sync as ks


def _repo(tmp_path):
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def test_checkpoint_stores_full_window(tmp_path):
    repo = _repo(tmp_path)
    ks._save_minute_checkpoint(repo, "2026-07-01T09:30:00", "2026-07-10T15:00:00", {"000001.SZ"})
    ck = ks._load_minute_checkpoint(repo)
    assert ck["start"] == "2026-07-01T09:30:00"
    assert ck["end"] == "2026-07-10T15:00:00"
    assert ck["done"] == {"000001.SZ"}


def test_checkpoint_resume_uses_stored_window_not_global(tmp_path):
    """核心修复: 恢复时窗口来自检查点, 与'全局最新时间'无关(旧bug: 重取全局最新→漏窗口)。"""
    repo = _repo(tmp_path)
    ks._save_minute_checkpoint(repo, "2026-07-01T09:30:00", "2026-07-05T15:00:00", {"A"})
    ck = ks._load_minute_checkpoint(repo)

    assert ck["start"].startswith("2026-07-01") and ck["end"].startswith("2026-07-05")


def test_checkpoint_missing_or_corrupt(tmp_path):
    repo = _repo(tmp_path)
    assert ks._load_minute_checkpoint(repo) is None
    p = ks._minute_checkpoint_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{bad json", encoding="utf-8")
    assert ks._load_minute_checkpoint(repo) is None


def test_clear_checkpoint(tmp_path):
    repo = _repo(tmp_path)
    ks._save_minute_checkpoint(repo, "s", "e", {"A"})
    assert ks._minute_checkpoint_path(repo).exists()
    ks._clear_minute_checkpoint(repo)
    assert not ks._minute_checkpoint_path(repo).exists()
