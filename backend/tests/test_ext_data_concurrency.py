from __future__ import annotations

import inspect
import re
import threading

import polars as pl

from app.services.ext_data import (
    ExtConfig,
    ExtConfigStore,
    ExtField,
    PullConfig,
    write_ext_parquet,
)


def _cfg(cid="t1", mode="snapshot"):
    return ExtConfig(id=cid, label="测试表", mode=mode,
                     fields=[ExtField("symbol", "string"), ExtField("v", "float")])


def _df(sym: str, v: float) -> pl.DataFrame:
    return pl.DataFrame({"symbol": [sym], "v": [v]})


def test_concurrent_writers_do_not_lose_rows(tmp_path, monkeypatch):

    cfg = _cfg()
    n = 16
    errs: list[Exception] = []

    def w(i: int):
        try:
            write_ext_parquet(_df(f"6{i:05d}", float(i)), cfg, tmp_path)
        except Exception as e:                      # pragma: no cover
            errs.append(e)

    ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, errs
    out = pl.read_parquet(tmp_path / "ext_data" / "t1" / "part.parquet")
    assert out.height == n, (
        f"并发写 {n} 行只剩 {out.height} 行 —— 读改写临界区没锁住, 丢更新复发")


def test_write_is_atomic_publish(tmp_path, monkeypatch):
    """棘轮(源码形态): write_ext_parquet 必须经 atomic_write_via 发布,
    不许出现 `df.write_parquet(out_path)` 直写目标。"""
    from app.services import ext_data as m
    src = inspect.getsource(m.write_ext_parquet)
    assert "atomic_write_via" in src, "写盘没走原子发布"
    assert not re.search(r"\.write_parquet\(out_path\)", src), (
        "又出现了直写目标路径 —— 读者会读到半文件")
    assert "path_lock" in src, "读改写临界区没有锁"


def test_update_pull_result_preserves_user_edits(tmp_path):
    store = ExtConfigStore(tmp_path)
    cfg = _cfg("t2")
    cfg.pull = PullConfig(url="http://old", enabled=True, schedule_minutes=1440)
    store.upsert(cfg)


    user = store.get("t2")
    user.pull.url = "http://new"
    user.pull.schedule_minutes = 5
    store.upsert(user)


    store.update_pull_result("t2", last_status="success", last_rows=42)
    latest = store.get("t2")
    assert latest.pull.url == "http://new", "运行态回写把用户改的 url 覆盖回旧值了"
    assert latest.pull.schedule_minutes == 5, "运行态回写把用户改的间隔覆盖回旧值了"
    assert latest.pull.last_status == "success" and latest.pull.last_rows == 42


def test_update_pull_result_missing_config_is_noop(tmp_path):
    ExtConfigStore(tmp_path).update_pull_result("ghost", last_status="success")


def test_ext_pull_loop_uses_field_scoped_writes():
    """棘轮: 拉取循环里不许再对整配置对象 upsert(运行态回写只能走 update_pull_result)。"""
    from app.services import ext_pull as m
    src = inspect.getsource(m.PullScheduler._run_loop)
    assert "update_pull_result" in src
    assert "store.upsert(" not in src, (
        "_run_loop 又出现整对象 upsert —— 长网络请求期间用户的配置修改会被覆盖")


def test_no_duplicate_method_definitions_in_ext_pull():
    """`_run_loop` 曾被完整定义两次(后者静默覆盖前者)。Python 不报错, 只有棘轮能拦。"""
    from app.services import ext_pull as m
    src = inspect.getsource(m)
    names = re.findall(r"^\s{4}(?:async )?def (\w+)\(", src, re.M)
    dups = {n for n in names if names.count(n) > 1}
    assert not dups, f"ext_pull 里方法被重复定义(后者静默覆盖前者): {dups}"


def test_truncation_stats_since_until_filter():
    """since/until 按 ts 日期前缀过滤 —— 用于切开 headroom 修复前/后, 而不是只能按月。"""
    import inspect


    from app.api.remote.tasks import diag as m
    src = inspect.getsource(m.ai_truncation_stats)
    assert 'if _since:' in src and 'if _until:' in src, "since/until 过滤逻辑缺失"
    assert 'str(r.get("ts", ""))[:10] >= _since' in src, "since 不是按 ts 日期前缀比较"
