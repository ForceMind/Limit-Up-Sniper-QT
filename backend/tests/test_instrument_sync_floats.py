"""instruments 每日全量同步的股本继承(修: sync_floats 回填被覆盖冲掉 → 活跃换手榜空)。"""
import polars as pl

from app.services import instrument_sync


class _Prov:
    def __init__(self, df):
        self._df = df

    def get_instruments(self, _kind):
        return self._df


def _sync_with(monkeypatch, tmp_path, df):
    monkeypatch.setattr("app.data_providers.registry.get_provider", lambda *_: _Prov(df))
    return instrument_sync.sync_instruments(tmp_path)


def test_float_shares_survive_full_overwrite(monkeypatch, tmp_path):

    day1 = pl.DataFrame({"symbol": ["000001.SZ", "600000.SH"], "name": ["平安银行", "浦发银行"]})
    assert _sync_with(monkeypatch, tmp_path, day1) == 2
    p = tmp_path / "instruments" / "instruments.parquet"
    filled = pl.read_parquet(p).with_columns(
        pl.Series("float_shares", [1.94e10, 2.9e10]))
    filled.write_parquet(p)

    day2 = pl.DataFrame({"symbol": ["000001.SZ", "600000.SH", "300001.SZ"],
                         "name": ["平安银行", "浦发银行", "特锐德"]})
    assert _sync_with(monkeypatch, tmp_path, day2) == 3
    got = pl.read_parquet(p).sort("symbol")
    by = {r["symbol"]: r["float_shares"] for r in got.iter_rows(named=True)}
    assert by["000001.SZ"] == 1.94e10
    assert by["600000.SH"] == 2.9e10
    assert by["300001.SZ"] is None

    day3 = pl.DataFrame({"symbol": ["000001.SZ", "600000.SH"],
                         "name": ["平安银行", "浦发银行"],
                         "float_shares": [2.0e10, None]})
    assert _sync_with(monkeypatch, tmp_path, day3) == 2
    by3 = {r["symbol"]: r["float_shares"]
           for r in pl.read_parquet(p).iter_rows(named=True)}
    assert by3["000001.SZ"] == 2.0e10
    assert by3["600000.SH"] == 2.9e10
