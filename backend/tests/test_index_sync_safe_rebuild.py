from __future__ import annotations

import polars as pl

from app.datacore.repository import DataStore, KlineRepository
from app.services.index_sync import CORE_INDICES, sync_core_index_daily_biying


def _mk_raw(symbols: list[str], dates: list[str], base_price: float = 10.0) -> pl.DataFrame:
    rows = []
    for sym in symbols:
        for i, d in enumerate(dates):
            rows.append({
                "symbol": sym, "date": d,
                "open": base_price + i, "high": base_price + i + 1,
                "low": base_price + i - 1, "close": base_price + i,
                "volume": 10000.0 + i, "amount": 100000.0 + i,
            })
    df = pl.DataFrame(rows)
    return df.with_columns(pl.col("date").str.to_date("%Y-%m-%d"))


_OLD_DATES = ["2026-01-05", "2026-01-06", "2026-01-07"]


def _seed_old_data(repo: KlineRepository) -> tuple[pl.DataFrame, pl.DataFrame]:
    """写入一批"旧"指数日K+enriched, 模拟已有历史数据(全部9只指数×3天)。"""
    from app.indicators.pipeline import compute_enriched

    raw = _mk_raw(CORE_INDICES, _OLD_DATES, base_price=100.0)
    repo.append_index_daily(raw)
    enriched = compute_enriched(raw, factors=None, instruments=None)
    repo.append_index_enriched(enriched)
    return raw, enriched


def _read_all(base_dir) -> pl.DataFrame:
    files = sorted(base_dir.rglob("*.parquet"))
    if not files:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")


def _dates_of(df: pl.DataFrame) -> set[str]:
    return {str(d) for d in df["date"].to_list()}


def test_upstream_total_failure_preserves_old_data(tmp_path, monkeypatch):
    '两个上游全挂(index_history 返回空表)'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed_old_data(repo)

    daily_dir = store.data_dir / "kline_index_daily"
    enriched_dir = store.data_dir / "kline_index_enriched"
    before_daily = _read_all(daily_dir)
    before_enriched = _read_all(enriched_dir)
    assert before_daily.height > 0 and before_enriched.height > 0, "前置条件: 旧数据必须先落盘"

    monkeypatch.setattr(
        "app.services.index_sources.index_history",
        lambda syms, days=400: (pl.DataFrame(), "none"),
    )

    n = sync_core_index_daily_biying(repo, days=30)

    assert n == 0, "两个上游都失败时必须诚实返回0, 不能假装成功"
    after_daily = _read_all(daily_dir)
    after_enriched = _read_all(enriched_dir)
    assert after_daily.height == before_daily.height, "旧 kline_index_daily 行数必须完全不变"
    assert after_enriched.height == before_enriched.height, "旧 kline_index_enriched 行数必须完全不变"
    assert _dates_of(after_daily) == set(_OLD_DATES), "旧日期必须还在, 没有被清空重来"
    assert set(after_daily["symbol"].to_list()) == set(CORE_INDICES)

    for sub in ("kline_index_daily", "kline_index_enriched"):
        assert not (store.data_dir / f"{sub}.staging").exists()
        assert not (store.data_dir / f"{sub}.bak").exists()


def test_successful_refresh_writes_new_data_without_dropping_history(tmp_path, monkeypatch):
    '全覆盖成功刷新: 新数据必须真正落盘, 不能修成"永远不更新"的假棘轮'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed_old_data(repo)

    new_dates = ["2026-02-10", "2026-02-11"]
    new_raw = _mk_raw(CORE_INDICES, new_dates, base_price=200.0)
    monkeypatch.setattr(
        "app.services.index_sources.index_history",
        lambda syms, days=400: (new_raw, "biying"),
    )

    n = sync_core_index_daily_biying(repo, days=30)

    assert n == new_raw.height
    daily_dir = store.data_dir / "kline_index_daily"
    enriched_dir = store.data_dir / "kline_index_enriched"
    after_daily = _read_all(daily_dir)
    after_enriched = _read_all(enriched_dir)

    assert _dates_of(after_daily) == set(_OLD_DATES) | set(new_dates)
    assert _dates_of(after_enriched) == set(_OLD_DATES) | set(new_dates)
    assert set(after_daily["symbol"].to_list()) == set(CORE_INDICES)
    fresh = after_daily.filter(pl.col("date").cast(pl.Utf8) == "2026-02-11")
    assert set(fresh["symbol"].to_list()) == set(CORE_INDICES), "新日期必须9只指数齐全"
    assert fresh["close"].min() >= 200.0, "新日期上必须是本次拉到的新值"
    for sub in ("kline_index_daily", "kline_index_enriched"):
        assert not (store.data_dir / f"{sub}.staging").exists()
        assert not (store.data_dir / f"{sub}.bak").exists()


def test_degraded_coverage_below_threshold_preserves_old_data(tmp_path, monkeypatch):
    """覆盖率不足半数(9只里仅2只) —— 视为"上游明显退化", 不得用局部数据顶替全量旧数据。"""
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed_old_data(repo)

    partial_syms = CORE_INDICES[:2]
    partial_raw = _mk_raw(partial_syms, ["2026-03-01"], base_price=300.0)
    monkeypatch.setattr(
        "app.services.index_sources.index_history",
        lambda syms, days=400: (partial_raw, "tencent"),
    )

    n = sync_core_index_daily_biying(repo, days=30)

    assert n == 0, "覆盖率不达标必须视同失败, 诚实返回0"
    daily_dir = store.data_dir / "kline_index_daily"
    after_daily = _read_all(daily_dir)
    assert _dates_of(after_daily) == set(_OLD_DATES), "旧数据必须原样保留"
    assert set(after_daily["symbol"].to_list()) == set(CORE_INDICES)


def test_degraded_coverage_above_threshold_still_writes(tmp_path, monkeypatch):
    '覆盖率达标(9只里6只, ≥ceil(9*0.5)=5)'
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed_old_data(repo)

    partial_syms = CORE_INDICES[:6]
    partial_raw = _mk_raw(partial_syms, ["2026-04-01"], base_price=400.0)
    monkeypatch.setattr(
        "app.services.index_sources.index_history",
        lambda syms, days=400: (partial_raw, "biying"),
    )

    n = sync_core_index_daily_biying(repo, days=30)

    assert n == partial_raw.height
    daily_dir = store.data_dir / "kline_index_daily"
    after_daily = _read_all(daily_dir)
    assert _dates_of(after_daily) == set(_OLD_DATES) | {"2026-04-01"}
    fresh = after_daily.filter(pl.col("date").cast(pl.Utf8) == "2026-04-01")
    assert set(fresh["symbol"].to_list()) == set(partial_syms), "达标的部分响应必须被写进去"

    old_rows = after_daily.filter(pl.col("date").cast(pl.Utf8) == _OLD_DATES[0])
    assert set(old_rows["symbol"].to_list()) == set(CORE_INDICES)


def test_startup_recovers_interrupted_swap(tmp_path):
    """进程在两次 rename 之间被杀: 只剩 base.bak(旧数据完整) + 可能的空/残缺 base。

    下次 DataStore() 启动必须自动从 .bak 接回旧数据, 不能永久卡在"两份都不完整"状态。
    """
    store = DataStore(tmp_path)
    repo = KlineRepository(store)
    _seed_old_data(repo)

    daily_dir = store.data_dir / "kline_index_daily"
    before = _read_all(daily_dir)
    assert before.height > 0


    backup = store.data_dir / "kline_index_daily.bak"
    daily_dir.rename(backup)
    daily_dir.mkdir(parents=True)

    store2 = DataStore(tmp_path)
    recovered = _read_all(store2.data_dir / "kline_index_daily")
    assert recovered.height == before.height, "必须从 .bak 完整接回, 不能丢数据"
    assert not backup.exists(), "接回后 .bak 应已被消费(改名为 base), 不留残留"
