from __future__ import annotations

import json
import threading

import pytest

from app.services import preferences


@pytest.fixture(autouse=True)
def _tmp_data_dir(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    yield


def test_concurrent_saves_do_not_lose_updates():
    """N 个线程各写各的 key, 最终一个都不能少(丢更新判据)。"""
    n = 40
    errors: list[BaseException] = []
    start = threading.Barrier(n)

    def worker(i: int) -> None:
        try:
            start.wait(timeout=10)
            preferences.save({f"k{i}": i})
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors, f"并发写抛异常: {errors[:3]}"
    assert not any(t.is_alive() for t in threads), "有线程卡死(锁用错了?)"

    final = preferences.load()
    missing = [i for i in range(n) if final.get(f"k{i}") != i]
    assert not missing, f"丢更新: {len(missing)}/{n} 个 key 不见了, 例如 {missing[:5]}"


def test_concurrent_saves_never_publish_corrupt_json():
    """并发写期间, 文件在任何时刻都必须是完整可解析的 JSON(固定 tmp 名判据)。"""
    stop = threading.Event()
    bad: list[str] = []
    path = preferences._path()
    preferences.save({"seed": 1})

    def reader() -> None:
        while not stop.is_set():
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            except OSError:
                continue
            try:
                json.loads(text)
            except Exception:
                bad.append(text[:120])
                return

    r = threading.Thread(target=reader, daemon=True)
    r.start()
    writers = [threading.Thread(target=lambda i=i: [preferences.save({f"w{i}": "x" * (i * 37)})
                                                    for _ in range(20)])
               for i in range(8)]
    for t in writers:
        t.start()
    for t in writers:
        t.join(timeout=30)
    stop.set()
    r.join(timeout=5)
    assert not bad, f"读到了损坏的 preferences.json: {bad[0]!r}"


def test_no_fixed_tmp_file_left_behind():
    """不许再出现共享的固定临时名(它就是缺陷本身)。"""
    preferences.save({"a": 1})
    d = preferences._path().parent
    assert not (d / "preferences.json.tmp").exists(), "固定名 tmp 又回来了"
    assert not list(d.glob("*.tmp")), f"有 tmp 残留: {[p.name for p in d.glob('*.tmp')]}"


def test_interval_setter_goes_through_save():
    """set_realtime_quote_interval 曾是唯一绕开 save 的读-改-写, 不能倒退。"""
    preferences.save({"keep_me": "yes"})
    preferences.set_realtime_quote_interval(3.5)
    final = preferences.load()
    assert final.get("realtime_quote_interval") == 3.5
    assert final.get("keep_me") == "yes", "setter 绕开 save, 覆盖掉了别的设置"
