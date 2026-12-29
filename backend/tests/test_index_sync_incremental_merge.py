from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.datacore.repository import DataStore, KlineRepository
from app.indicators.pipeline import compute_enriched
from app.services.index_sync import (
    CORE_INDICES,
    _rebuild_index_tables_staged,
    sync_core_index_daily_biying,
)


def _mk_raw(symbols: list[str], dates: list[str], base_price: float = 100.0) -> pl.DataFrame:
    rows = []
    for sym in symbols:
        for i, d in enumerate(dates):
            rows.append({
                "symbol": sym, "date": d,
                "open": base_price + i, "high": base_price + i + 1,
                "low": base_price + i - 1, "close": base_price + i,
                "volume": 10000.0 + i, "amount": 100000.0 + i,
            })
    return pl.DataFrame(rows).with_columns(pl.col("date").str.to_date("%Y-%m-%d"))


def _seq_dates(start: str, n: int) -> list[str]:
    d0 = date.fromisoformat(start)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(n)]


def _seed(repo: KlineRepository, dates: list[str], base_price: float = 100.0) -> None:
    raw = _mk_raw(CORE_INDICES, dates, base_price=base_price)
    repo.append_index_daily(raw)
    repo.append_index_enriched(compute_enriched(raw, factors=None, instruments=None))


def _partition_dates(base: Path) -> set[str]:
    if not base.exists():
        return set()
    return {d.name[5:] for d in base.glob("date=*") if d.is_dir() and any(d.glob("*.parquet"))}


def _read_all(base: Path) -> pl.DataFrame:
    files = sorted(base.rglob("*.parquet"))
    if not files:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")


OLD_DATES = _seq_dates("2026-01-01", 40)


NEW_WINDOW = OLD_DATES[-3:] + ["2026-02-10", "2026-02-11"]


def test_incremental_sync_keeps_existing_history(tmp_path):
    """已有 40 天历史 + 一次只带回 5 天的增量同步 —— 历史必须一天不少地留下。

    这是评审复现的稳态场景: 每天跑一次盘后管道, 每次都把 365 天砍成 31 天。
    """
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)

    daily_dir = store.data_dir / "kline_index_daily"
    enriched_dir = store.data_dir / "kline_index_enriched"
    assert _partition_dates(daily_dir) == set(OLD_DATES), "前置条件: 40 天历史已落盘"

    new_raw = _mk_raw(CORE_INDICES, NEW_WINDOW, base_price=200.0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.index_sources.index_history",
                   lambda syms, days=400: (new_raw, "biying"))

        n = sync_core_index_daily_biying(repo, days=4)

    assert n == new_raw.height, "写入行数应如实返回本次拉到的行数"
    expect = set(OLD_DATES) | {"2026-02-10", "2026-02-11"}
    assert _partition_dates(daily_dir) == expect, "旧历史必须全部保留, 新日期追加进去"
    assert _partition_dates(enriched_dir) == expect, "enriched 同样不能被截断"


    after = _read_all(daily_dir)
    newest = after.filter(pl.col("date") == date.fromisoformat("2026-02-11"))
    assert set(newest["symbol"].to_list()) == set(CORE_INDICES)

    overlap = after.filter(pl.col("date") == date.fromisoformat(OLD_DATES[-1]))
    assert overlap["close"].max() >= 200.0, "重叠日期应被本次新数据覆盖"


def test_incremental_sync_does_not_null_out_boundary_prev_close(tmp_path):
    '窗口首日的 prev_close 不得被"算不出来的空值"覆盖掉表里原本正确的值'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)

    boundary = OLD_DATES[-3]
    enriched_dir = store.data_dir / "kline_index_enriched"
    before = pl.read_parquet(enriched_dir / f"date={boundary}" / "part.parquet")
    assert before["prev_close"].null_count() == 0, "前置条件: 边界日原本有正确的前收盘"

    new_raw = _mk_raw(CORE_INDICES, NEW_WINDOW, base_price=200.0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.index_sources.index_history",
                   lambda syms, days=400: (new_raw, "biying"))
        sync_core_index_daily_biying(repo, days=4)

    after = pl.read_parquet(enriched_dir / f"date={boundary}" / "part.parquet")
    assert after["prev_close"].null_count() == 0, "边界日的前收盘被空值覆盖了"


def test_explicit_rebuild_refuses_to_truncate_history(tmp_path):
    """显式全量重建也不许拿一个月的数据顶掉 40 天历史 —— 拒绝替换, 降级为合并。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)

    new_raw = _mk_raw(CORE_INDICES, NEW_WINDOW, base_price=200.0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.index_sources.index_history",
                   lambda syms, days=400: (new_raw, "biying"))
        sync_core_index_daily_biying(repo, days=30, mode="rebuild")

    daily_dir = store.data_dir / "kline_index_daily"
    assert set(OLD_DATES).issubset(_partition_dates(daily_dir)), \
        "全量重建的日期范围校验没生效, 历史被截断了"


def test_explicit_rebuild_still_replaces_when_history_retained(tmp_path):
    """保留了绝大部分历史的全量重建仍然照做 —— 校验不能严到让重建永远不可用。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)


    polluted = OLD_DATES[10]
    rebuild_dates = [d for d in OLD_DATES if d != polluted] + ["2026-02-10", "2026-02-11"]
    new_raw = _mk_raw(CORE_INDICES, rebuild_dates, base_price=300.0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.index_sources.index_history",
                   lambda syms, days=400: (new_raw, "biying"))
        sync_core_index_daily_biying(repo, days=400, mode="rebuild")

    daily_dir = store.data_dir / "kline_index_daily"
    assert _partition_dates(daily_dir) == set(rebuild_dates)
    assert polluted not in _partition_dates(daily_dir), "全量重建必须能删掉旧日期"


def test_first_build_on_empty_tables_uses_rebuild(tmp_path):
    """表里什么都没有时(首次建表)走全量重建, 不受"保留历史"校验影响。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)

    dates = _seq_dates("2026-03-01", 5)
    new_raw = _mk_raw(CORE_INDICES, dates, base_price=100.0)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.index_sources.index_history",
                   lambda syms, days=400: (new_raw, "biying"))
        n = sync_core_index_daily_biying(repo, days=400)

    assert n == new_raw.height
    assert _partition_dates(store.data_dir / "kline_index_daily") == set(dates)
    assert _partition_dates(store.data_dir / "kline_index_enriched") == set(dates)


REBUILD_DATES = OLD_DATES + ["2026-05-01", "2026-05-02"]


def _fail_publishing(monkeypatch, table: str, exc: BaseException) -> None:
    """让指定表的 `staging → base` 那一次 rename 失败(其它 rename 照常)。"""
    real_rename = Path.rename

    def _rename(self, target):
        if self.name == f"{table}.staging":
            raise exc
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _rename)


def _both_tables_dates(store) -> tuple[set[str], set[str]]:
    return (_partition_dates(store.data_dir / "kline_index_daily"),
            _partition_dates(store.data_dir / "kline_index_enriched"))


def test_second_table_swap_failure_rolls_back_both(tmp_path, monkeypatch):
    """第二张表切换失败 —— 两张表必须都停在旧版本, 不许一张新一张旧。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)

    new_raw = _mk_raw(CORE_INDICES, REBUILD_DATES, base_price=500.0)
    new_enriched = compute_enriched(new_raw, factors=None, instruments=None)

    _fail_publishing(monkeypatch, "kline_index_enriched", OSError("模拟切换失败"))
    with pytest.raises(OSError):
        _rebuild_index_tables_staged(repo, new_raw, new_enriched)
    monkeypatch.undo()

    daily_dates, enriched_dates = _both_tables_dates(store)
    assert daily_dates == enriched_dates, "两张表切到了不同版本(一张新一张旧)"
    assert daily_dates == set(OLD_DATES), "任一张失败就该整体回到旧版本"
    for sub in ("kline_index_daily", "kline_index_enriched"):
        assert not (store.data_dir / f"{sub}.staging").exists(), "不许留下半成品 staging"


def test_crash_between_two_swaps_recovers_to_consistent_state(tmp_path, monkeypatch):
    '进程在两张表切换之间被杀'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed(repo, OLD_DATES)

    new_raw = _mk_raw(CORE_INDICES, REBUILD_DATES, base_price=500.0)
    new_enriched = compute_enriched(new_raw, factors=None, instruments=None)

    _fail_publishing(monkeypatch, "kline_index_enriched", KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        _rebuild_index_tables_staged(repo, new_raw, new_enriched)
    monkeypatch.undo()


    store2 = DataStore(tmp_path)
    daily_dates, enriched_dates = _both_tables_dates(store2)
    assert daily_dates == enriched_dates, "重启恢复之后两张表版本仍然不一致"
    assert daily_dates == set(OLD_DATES), "未提交的切换必须整体回滚到旧版本"


    store3 = DataStore(tmp_path)
    assert _both_tables_dates(store3) == (set(OLD_DATES), set(OLD_DATES))
    for sub in ("kline_index_daily", "kline_index_enriched"):
        assert not (store3.data_dir / f"{sub}.staging").exists()
        assert not (store3.data_dir / f"{sub}.bak").exists()
