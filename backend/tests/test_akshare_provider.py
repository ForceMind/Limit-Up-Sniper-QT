'AKShare provider 测试: 全程注入假 akshare 模块, 不联网'
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import types
from pathlib import Path

import pandas as pd
import polars as pl
import pytest

from app.data_providers import http_client
from app.data_providers.akshare_provider import (
    AkshareProvider,
    AkshareUnavailableError,
)
from app.data_providers.akshare_source import DEFAULT_RPM, CallSource, rpm_from_env
from app.data_providers.http_client import RateLimitTimeout, SourceError, SourceOpenError
from app.data_providers.registry import get_provider

BACKEND = Path(__file__).resolve().parents[1]


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def time(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s

    def advance(self, s: float) -> None:
        self.t += s


def _source(clock: FakeClock, rpm: int = 6000, **kw) -> CallSource:
    return CallSource("akshare_t", rpm=rpm, time_fn=clock.time, sleep_fn=clock.sleep,
                      register=False, **kw)


def _stock_df(unit: str, rows=((dt.date(2026, 10, 22), 10.0, 10.5, 10.8, 9.9, 100_000.0),
                               (dt.date(2026, 10, 23), 10.5, 10.4, 10.9, 10.2, 120_000.0))):
    """腾讯个股日线形状。rows 的最后一项是**股**数; unit='lots' 时 volume 列写成手。
    amount 按 成交均价≈收盘价 给(元), 这是单位判定依据。"""
    recs = []
    for d, o, c, h, low, shares in rows:
        recs.append({
            "date": d, "open": o, "close": c, "high": h, "low": low,
            "volume": shares / 100.0 if unit == "lots" else shares,
            "turnover": 0.0123,
            "amount": shares * c,
        })
    return pd.DataFrame(recs)


def _index_df():

    return pd.DataFrame([
        {"date": dt.date(2026, 10, 22), "open": 3714.48, "close": 3658.03, "high": 3714.48,
         "low": 3649.86, "amount": 437_691_963.0},
        {"date": dt.date(2026, 10, 23), "open": 3623.57, "close": 3690.48, "high": 3691.40,
         "low": 3574.27, "amount": 552_842_912.0},
    ])


class FakeAk(types.ModuleType):
    """假 akshare: 记录每次调用, 按代码返回预置表或抛异常。"""

    __version__ = "9.9.9-fake"

    def __init__(self) -> None:
        super().__init__("akshare")
        self.calls: list[tuple[str, dict]] = []
        self.stock: dict[str, object] = {}
        self.index: dict[str, object] = {}
        self.dataset: dict[str, object] = {}

    def _resolve(self, table, key):
        out = table[key]
        if isinstance(out, Exception):
            raise out
        return out

    def stock_zh_a_hist_tx(self, symbol, start_date="19000101", end_date="20500101",
                           adjust="", timeout=None):
        self.calls.append(("stock_zh_a_hist_tx", {"symbol": symbol, "start_date": start_date,
                                                  "end_date": end_date, "adjust": adjust,
                                                  "timeout": timeout}))
        return self._resolve(self.stock, symbol)

    def stock_zh_index_daily_tx(self, symbol, start_date="", end_date=""):
        self.calls.append(("stock_zh_index_daily_tx", {"symbol": symbol, "start_date": start_date,
                                                       "end_date": end_date}))
        return self._resolve(self.index, symbol)

    def __getattr__(self, name):
        if name.startswith("stock_") and name in self.__dict__.get("dataset", {}):
            def _fn(**kw):
                self.calls.append((name, kw))
                return self._resolve(self.dataset, name)
            return _fn
        raise AttributeError(name)


@pytest.fixture
def ak(monkeypatch):
    fake = FakeAk()
    monkeypatch.setitem(sys.modules, "akshare", fake)
    return fake


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def provider(clock):
    return AkshareProvider(source=_source(clock))


def test_stock_daily_columns_source_and_shares_unit_converted_to_lots(ak, provider):
    ak.stock["sh600519"] = _stock_df("shares")
    out = provider.get_daily(["600519.SH"], dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 23), "stock")
    assert out.columns == ["symbol", "source", "date", "open", "high", "low", "close",
                           "volume", "amount", "prev_close"]
    assert out["symbol"].to_list() == ["600519", "600519"]
    assert out["source"].to_list() == ["akshare", "akshare"]
    assert out["volume"].to_list() == [1000.0, 1200.0]
    assert out["amount"].to_list() == [100_000.0 * 10.5, 120_000.0 * 10.4]
    assert out["prev_close"].null_count() == 2
    assert out["date"].dtype == pl.Date
    call = ak.calls[0][1]
    assert call["symbol"] == "sh600519" and call["adjust"] == ""
    assert (call["start_date"], call["end_date"]) == ("20261001", "20261023")
    assert call["timeout"] and call["timeout"] > 0


def test_stock_daily_lots_unit_kept_as_is(ak, provider):
    ak.stock["sz000001"] = _stock_df("lots")
    out = provider.get_daily(["000001"], None, None, "stock")
    assert out["volume"].to_list() == [1000.0, 1200.0]
    assert out["symbol"].to_list() == ["000001", "000001"]
    assert ak.calls[0][1]["symbol"] == "sz000001"
    assert ak.calls[0][1]["start_date"] == "19000101"


def test_both_units_in_one_batch_end_up_same_scale(ak, provider):
    ak.stock["sh600519"] = _stock_df("shares")
    ak.stock["sz000001"] = _stock_df("lots")
    out = provider.get_daily(["600519.SH", "000001.SZ"], None, None, "stock")
    by = {s[0]: d["volume"].to_list() for s, d in out.group_by("symbol")}
    assert by["600519"] == by["000001"] == [1000.0, 1200.0]
    assert provider.last_failed_symbols == []


def test_undeterminable_volume_unit_fails_symbol_instead_of_guessing(ak, provider):
    bad = _stock_df("shares")
    bad["amount"] = bad["amount"] / 10.0
    ak.stock["sh600519"] = bad
    ak.stock["sz000001"] = _stock_df("lots")
    out = provider.get_daily(["600519.SH", "000001.SZ"], None, None, "stock")
    assert provider.last_failed_symbols == ["600519.SH"]
    assert out["symbol"].unique().to_list() == ["000001"]


def test_suspended_days_filtered_and_all_zero_volume_does_not_crash(ak, provider):
    df = _stock_df("shares")
    df.loc[0, ["open", "high", "volume", "amount"]] = 0.0
    ak.stock["sh600519"] = df
    out = provider.get_daily(["600519.SH"], None, None, "stock")
    assert out["date"].to_list() == [dt.date(2026, 10, 23)]
    allzero = df.copy()
    allzero[["open", "high", "volume", "amount"]] = 0.0
    ak.stock["sh600000"] = allzero
    assert provider.get_daily(["600000.SH"], None, None, "stock").is_empty()
    assert provider.last_failed_symbols == []


def test_index_daily_maps_symbol_and_relabels_mislabeled_amount_as_volume(ak, provider):
    ak.index["sh000001"] = _index_df()
    out = provider.get_daily(["000001.SH"], dt.datetime(2026, 10, 22), None, "index")
    assert ak.calls[0][0] == "stock_zh_index_daily_tx"
    assert ak.calls[0][1]["symbol"] == "sh000001"
    assert ak.calls[0][1]["start_date"] == "20261022"
    assert out["symbol"].unique().to_list() == ["000001.SH"]
    assert out["source"].unique().to_list() == ["akshare"]
    assert out["volume"].to_list() == [437_691_963.0, 552_842_912.0]
    assert out["amount"].null_count() == 2
    assert out["prev_close"].null_count() == 2


def test_index_bare_code_is_rejected_per_symbol(ak, provider):
    ak.index["sh000001"] = _index_df()
    out = provider.get_daily(["000001", "000001.SH"], None, None, "index")
    assert provider.last_failed_symbols == ["000001"]
    assert out["symbol"].unique().to_list() == ["000001.SH"]


def test_unsupported_asset_type_raises(ak, provider):
    with pytest.raises(ValueError):
        provider.get_daily(["510300.SH"], None, None, "etf")


def test_single_symbol_failure_is_recorded_and_does_not_affect_rest(ak, provider):
    ak.stock["sh600519"] = ConnectionError("boom")
    ak.stock["sz000001"] = _stock_df("lots")
    out = provider.get_daily(["600519.SH", "000001.SZ"], None, None, "stock")
    assert provider.last_failed_symbols == ["600519.SH"]
    assert out["symbol"].unique().to_list() == ["000001"]
    ak.stock["sh600519"] = _stock_df("shares")
    provider.get_daily(["600519.SH"], None, None, "stock")
    assert provider.last_failed_symbols == []


def test_empty_table_is_not_failure_and_never_trips_breaker(ak, clock):
    src = _source(clock)
    prov = AkshareProvider(source=src)
    ak.stock["sz000001"] = pd.DataFrame()
    for _ in range(20):
        out = prov.get_daily(["000001.SZ"], None, None, "stock")
        assert out.is_empty() and prov.last_failed_symbols == []
    assert src.stats()["breaker_state"] == "closed"
    assert src.stats()["empty_results"] == 20


def test_empty_symbol_list_returns_empty(provider):
    assert provider.get_daily([], None, None, "stock").is_empty()


def test_breaker_opens_after_consecutive_failures_and_short_circuits_without_calling_fn(clock):
    src = _source(clock)
    n = {"calls": 0}

    def boom():
        n["calls"] += 1
        raise ConnectionError("x")

    with pytest.raises(SourceError):
        src.call(boom, retries=7)
    assert n["calls"] == 8 and src.stats()["breaker_state"] == "open"
    with pytest.raises(SourceOpenError):
        src.call(boom)
    assert n["calls"] == 8
    assert src.stats()["short_circuited"] >= 1
    clock.advance(31)
    with pytest.raises(SourceError):
        src.call(boom, retries=0)
    assert n["calls"] == 9


def test_breaker_recovers_after_successful_probe(clock):
    src = _source(clock)

    def boom():
        raise ConnectionError("x")

    with pytest.raises(SourceError):
        src.call(boom, retries=7)
    clock.advance(31)
    assert src.call(lambda: "ok") == "ok"
    assert src.stats()["breaker_state"] == "closed"


def test_rate_limit_timeout_is_failure_not_forced_through(clock):
    src = _source(clock, rpm=1, acquire_timeout_s=0.0)
    n = {"calls": 0}

    def fn():
        n["calls"] += 1
        return 1

    for _ in range(10):
        src.call(fn)
    with pytest.raises(RateLimitTimeout):
        src.call(fn)
    assert n["calls"] == 10
    assert src.stats()["rate_limited"] == 1


def test_probe_slot_released_when_rate_limit_times_out_in_half_open(clock):
    src = _source(clock, rpm=1, acquire_timeout_s=0.0)

    def boom():
        raise ConnectionError("x")

    with pytest.raises(SourceError):
        src.call(boom, retries=7)
    assert src.stats()["breaker_state"] == "open"
    clock.advance(31)
    src._limiter._tokens = 0.0
    with pytest.raises(RateLimitTimeout):
        src.call(lambda: 1)
    assert src._breaker._probe_inflight is False
    assert src.stats()["breaker_state"] == "open"


def test_retry_backoff_uses_injected_sleep(clock):
    src = _source(clock)
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] < 3:
            raise TimeoutError("t")
        return "ok"

    t0 = clock.t
    assert src.call(flaky, retries=2) == "ok"
    assert clock.t - t0 == pytest.approx(0.5 + 1.5)
    assert src.stats()["retries"] == 2


def test_stats_registered_in_source_registry_and_honest(clock):
    src = CallSource("akshare_reg_test", rpm=60, time_fn=clock.time, sleep_fn=clock.sleep)
    try:
        src.call(lambda: [1])
        st = http_client.all_stats()["akshare_reg_test"]
        assert st["rpm_limit"] == 60 and st["rpm_used_1min"] == 1
        assert st["breaker_state"] == "closed" and st["requests"] == 1
    finally:
        http_client._REGISTRY.pop("akshare_reg_test", None)


def test_rpm_from_env(monkeypatch):
    monkeypatch.delenv("AKSHARE_RPM", raising=False)
    assert rpm_from_env() == DEFAULT_RPM
    monkeypatch.setenv("AKSHARE_RPM", "7")
    assert rpm_from_env() == 7
    for bad in ("abc", "0", "-3", ""):
        monkeypatch.setenv("AKSHARE_RPM", bad)
        assert rpm_from_env() == DEFAULT_RPM


def test_not_installed_raises_clear_error_and_status_is_honest(monkeypatch, provider):
    monkeypatch.setitem(sys.modules, "akshare", None)
    with pytest.raises(AkshareUnavailableError) as ei:
        provider.get_daily(["600519.SH"], None, None, "stock")
    assert "未安装 akshare" in str(ei.value)
    with pytest.raises(AkshareUnavailableError):
        provider.get_zt_pool("2026-10-23")
    st = provider.status()
    assert st["installed"] is False and st["version"] is None and st["available"] is False


def test_status_reports_installed_version_breaker_and_usage(ak, clock):
    prov = AkshareProvider(source=_source(clock))
    ak.stock["sz000001"] = _stock_df("lots")
    prov.get_daily(["000001.SZ"], None, None, "stock")
    st = prov.status()
    assert st["installed"] is True and st["version"] == "9.9.9-fake"
    assert st["breaker_state"] == "closed" and st["available"] is True
    assert st["rpm_used_1min"] == 1 and st["rpm_limit"] == 6000
    ak.stock["sz000002"] = ConnectionError("x")
    prov.get_daily(["000002.SZ"], None, None, "stock")
    for _ in range(3):
        prov.get_daily(["000002.SZ"], None, None, "stock")
    st = prov.status()
    assert st["breaker_state"] == "open" and st["available"] is False


def test_capabilities_only_declare_daily_and_unsupported_methods_raise(provider):
    caps = provider.capabilities
    assert caps.daily is True
    assert not any([caps.instruments, caps.adj_factor, caps.minute, caps.realtime, caps.financial])
    for call in (lambda: provider.get_instruments("stock"),
                 lambda: provider.get_adj_factors([], None, None, "stock"),
                 lambda: provider.get_minute([], None, None, "stock"),
                 lambda: provider.get_realtime(),
                 lambda: provider.get_realtime_quotes([])):
        with pytest.raises(NotImplementedError):
            call()


def test_datasets_pass_ymd_dates_keep_chinese_columns_and_add_source(ak, provider):
    raw = pd.DataFrame({"代码": ["000011"], "名称": ["深物业A"], "龙虎榜净买额": [-12851723.21]})
    for fn in ("stock_lhb_detail_em", "stock_lhb_jgmmtj_em", "stock_zt_pool_em",
               "stock_zt_pool_dtgc_em", "stock_board_industry_name_ths",
               "stock_board_concept_name_ths", "stock_board_industry_index_ths",
               "stock_board_concept_index_ths"):
        ak.dataset[fn] = raw
    start, end = dt.date(2026, 10, 1), dt.datetime(2026, 10, 25)
    outs = [
        provider.get_lhb_detail(start, end),
        provider.get_lhb_institution_stats("2026-10-01", "20261025"),
        provider.get_zt_pool(dt.date(2026, 10, 23)),
        provider.get_dtgc_pool("20261023"),
        provider.get_ths_board_names("industry"),
        provider.get_ths_board_names("concept"),
        provider.get_ths_board_daily("industry", "半导体", start, end),
        provider.get_ths_board_daily("concept", "阿里巴巴概念", start, end),
    ]
    for out in outs:
        assert out.columns == ["代码", "名称", "龙虎榜净买额", "source"]
        assert out["source"].to_list() == ["akshare"]
        assert out["代码"].to_list() == ["000011"]
    called = {name: kw for name, kw in ak.calls}
    assert called["stock_lhb_detail_em"] == {"start_date": "20261001", "end_date": "20261025"}
    assert called["stock_lhb_jgmmtj_em"] == {"start_date": "20261001", "end_date": "20261025"}
    assert called["stock_zt_pool_em"] == {"date": "20261023"}
    assert called["stock_zt_pool_dtgc_em"] == {"date": "20261023"}
    assert called["stock_board_industry_name_ths"] == {}
    assert called["stock_board_industry_index_ths"] == {
        "symbol": "半导体", "start_date": "20261001", "end_date": "20261025"}
    assert called["stock_board_concept_index_ths"]["symbol"] == "阿里巴巴概念"


def test_dataset_rejects_bad_date_and_kind_and_propagates_failure(ak, provider):
    with pytest.raises(ValueError):
        provider.get_zt_pool("2026/10/23")
    with pytest.raises(ValueError):
        provider.get_ths_board_names("region")      # type: ignore[arg-type]
    ak.dataset["stock_zt_pool_em"] = ConnectionError("down")
    with pytest.raises(SourceError):
        provider.get_zt_pool("20261023")


def test_dataset_empty_frame_is_not_failure(ak, provider):
    ak.dataset["stock_zt_pool_em"] = pd.DataFrame(columns=["代码", "名称"])
    out = provider.get_zt_pool("20261023")
    assert out.is_empty() and "source" in out.columns


def test_registry_returns_akshare_and_unknown_still_raises():
    prov = get_provider("akshare")
    assert isinstance(prov, AkshareProvider) and prov.name == "akshare"
    assert get_provider("AKShare").name == "akshare"
    with pytest.raises(ValueError):
        get_provider("tushare")


def test_module_import_never_touches_akshare():
    """未装 akshare 时 import 必须成功; 顶层不得以任何形式(含 try/except 吞掉)去 import akshare。"""
    code = (
        "import sys\n"
        "seen = []\n"
        "class Finder:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'akshare' or name.startswith('akshare.'):\n"
        "            seen.append(name)\n"
        "            raise ImportError('blocked')\n"
        "sys.meta_path.insert(0, Finder())\n"
        "import app.data_providers.akshare_provider\n"
        "import app.data_providers.registry\n"
        "assert not seen, seen\n"
        "assert 'akshare' not in sys.modules\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                       cwd=str(BACKEND))
    assert r.returncode == 0, r.stderr
