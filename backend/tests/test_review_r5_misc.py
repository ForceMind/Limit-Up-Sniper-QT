"""评审R5 Batch D 杂项修复回归: 存储量重复累计、secrets 原子并发写。"""
from __future__ import annotations

import threading


def _write(p, nbytes: int):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * nbytes)


def test_compute_storage_no_double_count(tmp_path):
    """financials 曾算3次、pools 等 other_dirs 算2次 → 存储量虚高(评审R5 #9)。
    每个目录只应算一次。"""
    from app.api.data import _compute_storage

    _write(tmp_path / "financials" / "metrics" / "part.parquet", 1048576)
    _write(tmp_path / "pools" / "cache.parquet", 1048576)
    stats = _compute_storage(tmp_path)

    assert abs(stats["total_size_mb"] - 2.0) < 0.05, stats
    assert abs(stats["financials_size_mb"] - 1.0) < 0.05


def test_secrets_concurrent_save_no_lost_update(tmp_path, monkeypatch):
    """并发 save 不同字段: 读改写串行化后全部保留(评审R5 #8: 旧版无锁非原子会丢更新)。"""
    from app import secrets_store
    from app.services import atomic_io  # noqa: F401 (确保可导入)

    monkeypatch.setattr(secrets_store, "_path", lambda: tmp_path / "secrets.json")

    errs: list = []
    barrier = threading.Barrier(16)

    def _save(i):
        barrier.wait()
        try:
            secrets_store.save({f"key_{i}": f"val_{i}"})
        except Exception as e:
            errs.append(repr(e))

    ts = [threading.Thread(target=_save, args=(i,)) for i in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert not errs, errs[:3]
    final = secrets_store.load()
    for i in range(16):
        assert final.get(f"key_{i}") == f"val_{i}", f"key_{i} 丢失(并发丢更新)"


def test_secrets_save_is_atomic_no_tmp_leftover(tmp_path, monkeypatch):
    from app import secrets_store

    monkeypatch.setattr(secrets_store, "_path", lambda: tmp_path / "secrets.json")
    secrets_store.save({"ai_api_key": "sk-test"})
    assert secrets_store.load()["ai_api_key"] == "sk-test"
    assert not list(tmp_path.glob("*.tmp"))


def test_frontend_token_revoke_invalidates_server_side(tmp_path):
    """登出撤销: revoke_token 后服务端 verify_token 立即失效(评审R5 #6)。"""
    from app.services import frontend_users as fu

    reg = fu.register(str(tmp_path), "alice", "pw123456", ip="1.2.3.4")
    assert reg.get("status") == "ok"
    login = fu.login(str(tmp_path), "alice", "pw123456", ip="1.2.3.4", ua="t")
    token = login["token"]
    assert fu.verify_token(str(tmp_path), token) == "alice"
    assert fu.revoke_token(str(tmp_path), token) is True
    assert fu.verify_token(str(tmp_path), token) is None
    assert fu.revoke_token(str(tmp_path), token) is False
