from __future__ import annotations

import glob
from datetime import date
from pathlib import Path

import polars as pl

from app.indicators.pipeline import _scan_daily, run_pipeline


def _write_daily(daily_dir: Path, ds: str, df: pl.DataFrame):
    p = daily_dir / f"date={ds}" / "part.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p)


def test_scan_daily_mixed_schema_no_loss_both_orderings(tmp_path):
    daily = tmp_path / "kline_daily"

    _write_daily(daily, "2026-07-01", pl.DataFrame({
        "symbol": ["A"], "date": [date(2026, 7, 1)],
        "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
        "volume": [1], "amount": [1.0],
    }))
    _write_daily(daily, "2026-07-02", pl.DataFrame({
        "symbol": ["A"], "date": [date(2026, 7, 2)],
        "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
        "volume": [1], "amount": [1.0], "prev_close": [0.9],
    }))
    df = _scan_daily(daily).collect().sort("date")

    assert "prev_close" in df.columns
    assert df.filter(pl.col("date") == date(2026, 7, 1))["prev_close"].to_list() == [None]
    assert df.filter(pl.col("date") == date(2026, 7, 2))["prev_close"].to_list() == [0.9]


def test_scan_daily_extra_column_first_partition(tmp_path):

    daily = tmp_path / "kline_daily"
    _write_daily(daily, "2026-06-30", pl.DataFrame({
        "symbol": ["A"], "date": [date(2026, 6, 30)],
        "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
        "volume": [1], "amount": [1.0], "prev_close": [0.8],
    }))
    _write_daily(daily, "2026-07-01", pl.DataFrame({
        "symbol": ["A"], "date": [date(2026, 7, 1)],
        "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
        "volume": [1], "amount": [1.0],
    }))
    df = _scan_daily(daily).collect()
    assert df.height == 2
    assert "prev_close" in df.columns


def _synthetic_daily(daily_dir: Path, symbols: list[str], days: int):
    """构造 days 天、多只票的合成日K(价格随机游走, 保证指标可算)。"""
    import random
    rng = random.Random(0)
    base_day = date(2026, 5, 1)
    from datetime import timedelta
    for i in range(days):
        ds = (base_day + timedelta(days=i)).isoformat()
        rows = []
        for s in symbols:
            c = 10 + rng.uniform(-1, 1)
            rows.append({"symbol": s, "date": base_day + timedelta(days=i),
                         "open": c, "high": c + 0.2, "low": c - 0.2, "close": c,
                         "volume": 1000 + i, "amount": (1000 + i) * c})
        _write_daily(daily_dir, ds, pl.DataFrame(rows))


def test_full_rebuild_atomic_and_no_duplicates(tmp_path):
    daily = tmp_path / "kline_daily"
    _synthetic_daily(daily, ["000001", "600000", "300750"], days=8)

    n = run_pipeline(data_dir=tmp_path, new_dates_only=False)
    assert n > 0

    base = tmp_path / "kline_daily_enriched"

    assert not (tmp_path / "kline_daily_enriched.staging").exists()
    assert not (tmp_path / "kline_daily_enriched.bak").exists()

    files = glob.glob(str(base / "**" / "*.parquet"), recursive=True)
    assert files
    df = pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")
    dups = df.group_by(["symbol", "date"]).len().filter(pl.col("len") > 1).height
    assert dups == 0, f"发现 {dups} 个重复键"


def test_full_rebuild_preserves_data_on_empty_guard(tmp_path):

    daily = tmp_path / "kline_daily"
    _synthetic_daily(daily, ["000001"], days=6)
    run_pipeline(data_dir=tmp_path, new_dates_only=False)
    base = tmp_path / "kline_daily_enriched"
    before = len(list(base.glob("date=*")))
    assert before > 0

    for p in daily.glob("date=*"):
        for f in p.glob("*.parquet"):
            f.unlink()
    run_pipeline(data_dir=tmp_path, new_dates_only=False)
    assert len(list(base.glob("date=*"))) == before


def _enriched_part(root: Path, ds: str, sym: str):
    """在 root/date=ds/ 下写一个真实 parquet 分区。"""
    p = root / f"date={ds}" / "part.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": [sym], "date": [date.fromisoformat(ds)], "close": [1.0]}).write_parquet(p)


def test_recover_enriched_dirs_restores_from_bak(tmp_path):
    """崩溃在 base→bak、staging→base 之间: base 缺失 → 从 .bak 还原(评审R3 #6)。"""
    from app.indicators.pipeline import _recover_enriched_dirs
    base = tmp_path / "kline_daily_enriched"
    bak = tmp_path / "kline_daily_enriched.bak"
    staging = tmp_path / "kline_daily_enriched.staging"
    _enriched_part(bak, "2026-07-08", "A")
    _enriched_part(staging, "2026-07-09", "B")
    _recover_enriched_dirs(base)
    assert any(base.glob("date=*/*.parquet"))
    assert not bak.exists() and not staging.exists()


def test_recover_enriched_dirs_cleans_leftover_bak(tmp_path):
    """切换完成(base 有数据)但 .bak 没删掉: 清理 .bak。"""
    from app.indicators.pipeline import _recover_enriched_dirs
    base = tmp_path / "kline_daily_enriched"
    bak = tmp_path / "kline_daily_enriched.bak"
    _enriched_part(base, "2026-07-08", "A")
    _enriched_part(bak, "2026-07-07", "B")
    _recover_enriched_dirs(base)
    assert any(base.glob("date=*/*.parquet")) and not bak.exists()


def test_recover_never_deletes_bak_when_base_empty(tmp_path):

    from app.indicators.pipeline import _recover_enriched_dirs
    base = tmp_path / "kline_daily_enriched"
    bak = tmp_path / "kline_daily_enriched.bak"
    base.mkdir()
    _enriched_part(bak, "2026-07-08", "A")
    _recover_enriched_dirs(base)
    assert any(base.glob("date=*/*.parquet"))
    assert not bak.exists()


def test_datastore_startup_order_preserves_bak(tmp_path):

    from app.datacore.repository import DataStore
    bak = tmp_path / "kline_daily_enriched.bak"
    _enriched_part(bak, "2026-07-08", "A")
    DataStore(data_dir=str(tmp_path))
    base = tmp_path / "kline_daily_enriched"
    assert any(base.glob("date=*/*.parquet"))
    assert not bak.exists()
