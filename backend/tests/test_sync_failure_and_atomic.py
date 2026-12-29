from __future__ import annotations

import datetime as _dt
from types import SimpleNamespace

import polars as pl
import pytest

from app.datacore.capabilities import Cap, CapabilityLimits, CapabilitySet
from app.services import kline_sync
from app.services.kline_sync import (
    PartialSyncError,
    fetch_minute_single,
    sync_daily_batch,
    sync_minute_batch,
)


class _FlakyProvider:
    """前 N 批成功, 之后全失败 —— 模拟"部分批次拉取失败"。"""

    def __init__(self, ok_batches: int):
        self.ok = ok_batches
        self.calls = 0

    def get_daily(self, chunk, start, end, asset_type):
        self.calls += 1
        if self.calls > self.ok:
            raise RuntimeError("上游 503")
        return pl.DataFrame({"symbol": chunk, "date": ["2026-07-28"] * len(chunk),
                             "open": [1.0] * len(chunk), "high": [1.0] * len(chunk),
                             "low": [1.0] * len(chunk), "close": [1.0] * len(chunk),
                             "volume": [1.0] * len(chunk), "amount": [1.0] * len(chunk)})


def test_daily_partial_failure_raises(monkeypatch):
    """部分批次失败必须抛 PartialSyncError, 不能静默返回"成功的那部分"。"""
    from app.data_providers import registry
    monkeypatch.setattr(registry, "get_provider", lambda _n: _FlakyProvider(ok_batches=1))

    with pytest.raises(PartialSyncError, match="日K部分完成"):
        sync_daily_batch([f"{i:06d}.SZ" for i in range(30)], batch_size=10)


def test_daily_all_success_returns_data(monkeypatch):
    """全成功时正常返回 —— 不能因为加了失败检查就误伤正常路径。"""
    from app.data_providers import registry
    monkeypatch.setattr(registry, "get_provider", lambda _n: _FlakyProvider(ok_batches=99))

    df = sync_daily_batch([f"{i:06d}.SZ" for i in range(30)], batch_size=10)
    assert df.height == 30


def test_daily_batch_forwards_asset_type(monkeypatch):
    'bug1b: sync_daily_batch 之前硬编码 "stock" 传给 provider.get_daily, 指数/ETF'
    from app.data_providers import registry

    received: list[str] = []

    class _RecordingProvider:
        def get_daily(self, chunk, start, end, asset_type):
            received.append(asset_type)
            return pl.DataFrame({"symbol": chunk, "date": ["2026-07-28"] * len(chunk),
                                 "open": [1.0] * len(chunk), "high": [1.0] * len(chunk),
                                 "low": [1.0] * len(chunk), "close": [1.0] * len(chunk),
                                 "volume": [1.0] * len(chunk), "amount": [1.0] * len(chunk)})

    monkeypatch.setattr(registry, "get_provider", lambda _n: _RecordingProvider())

    sync_daily_batch(["000001.SH"], asset_type="index")
    assert received == ["index"], "asset_type 没有透传给 provider.get_daily"

    received.clear()
    sync_daily_batch(["000001.SZ"])
    assert received == ["stock"], "默认值必须保持旧行为(stock)"


class _PartialSymbolFailProvider:
    '整批调用本身不抛异常(不触发既有的整批失败分支), 但批内某个标的因上游异常'

    def __init__(self, fail_symbols: set[str]):
        self.fail_symbols = fail_symbols
        self.last_failed_symbols: list[str] = []

    def get_daily(self, chunk, start, end, asset_type):
        ok = [s for s in chunk if s not in self.fail_symbols]
        self.last_failed_symbols = [s for s in chunk if s in self.fail_symbols]
        if not ok:
            return pl.DataFrame()
        return pl.DataFrame({"symbol": ok, "date": ["2026-07-28"] * len(ok),
                             "open": [1.0] * len(ok), "high": [1.0] * len(ok),
                             "low": [1.0] * len(ok), "close": [1.0] * len(ok),
                             "volume": [1.0] * len(ok), "amount": [1.0] * len(ok)})


def test_daily_single_symbol_failure_inside_successful_batch_raises(monkeypatch):
    'bug2 回归: 2 只标的, 1 只因上游异常被吞空, 但 get_daily 这次调用本身没抛异常'
    from app.data_providers import registry
    provider = _PartialSymbolFailProvider(fail_symbols={"600519.SH"})
    monkeypatch.setattr(registry, "get_provider", lambda _n: provider)

    with pytest.raises(PartialSyncError) as exc_info:
        sync_daily_batch(["000001.SZ", "600519.SH"], batch_size=10)
    msg = str(exc_info.value)
    assert "600519.SH" in msg, f"错误信息没有指出具体失败的标的: {msg}"
    assert "1/2" in msg
    assert "已拉 1 行" in msg, f"成功那只(000001.SZ)的数据不该因为另一只失败被一起吞掉: {msg}"
    assert provider.last_failed_symbols == ["600519.SH"]


class _PartialMinuteSymbolFailProvider:
    '整批 get_minute 调用本身不抛异常, 但批内某只标的因上游异常被吞空'

    def __init__(self, fail_symbols: set[str]):
        self.fail_symbols = fail_symbols
        self.last_failed_minute_symbols: list[str] = []
        self.seen_chunks: list[list[str]] = []

    def get_minute(self, chunk, start, end, asset_type, freq="5m"):
        self.seen_chunks.append(list(chunk))
        ok = [s for s in chunk if s not in self.fail_symbols]
        self.last_failed_minute_symbols = [s for s in chunk if s in self.fail_symbols]
        if not ok:
            return pl.DataFrame()
        return pl.DataFrame({
            "symbol": ok,
            "asset_type": ["stock"] * len(ok),
            "source": ["biying"] * len(ok),
            "datetime": [_dt.datetime(2026, 7, 28, 9, 35)] * len(ok),
            "open": [1.0] * len(ok), "high": [1.0] * len(ok),
            "low": [1.0] * len(ok), "close": [1.0] * len(ok),
            "volume": [1.0] * len(ok), "amount": [1.0] * len(ok),
            "freq": ["5m"] * len(ok),
        })


def _minute_repo(tmp_path):
    """sync_and_persist_minute 只用到 repo.store.data_dir(+可选 register_parquet_view)。"""
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def _minute_capset():
    return CapabilitySet({Cap.KLINE_MINUTE_BATCH: CapabilityLimits(rpm=None, batch=10)})


def test_minute_single_symbol_failure_keeps_checkpoint(tmp_path, monkeypatch):
    '分钟K bug: 批内单标失败被静默吞掉 → 它照样被记进 done、检查点被清 = 永久空洞'
    from app.data_providers import registry
    provider = _PartialMinuteSymbolFailProvider(fail_symbols={"600519.SH"})
    monkeypatch.setattr(registry, "get_provider", lambda _n: provider)

    repo = _minute_repo(tmp_path)
    with pytest.raises(PartialSyncError) as exc_info:
        kline_sync.sync_and_persist_minute(["000001.SZ", "600519.SH"], repo, _minute_capset())

    msg = str(exc_info.value)
    assert "600519.SH" in msg, f"错误信息没有指出具体失败的标的: {msg}"

    ck = kline_sync._load_minute_checkpoint(repo)
    assert ck is not None, "检查点被清 → 失败标的下次不会被续传, 这段窗口永久丢失"
    assert ck["done"] == {"000001.SZ"}, \
        f"失败标的被当成已完成写进检查点了: {ck['done']}"


def test_minute_all_success_clears_checkpoint(tmp_path, monkeypatch):
    """全成功路径不能被误伤: 检查点必须照旧清掉, 返回写入行数而不是抛异常。"""
    from app.data_providers import registry
    provider = _PartialMinuteSymbolFailProvider(fail_symbols=set())
    monkeypatch.setattr(registry, "get_provider", lambda _n: provider)

    repo = _minute_repo(tmp_path)
    written = kline_sync.sync_and_persist_minute(["000001.SZ", "600519.SH"], repo, _minute_capset())

    assert written == 2
    assert kline_sync._load_minute_checkpoint(repo) is None, "全成功却留着检查点"


def test_minute_batch_level_failure_still_keeps_checkpoint(tmp_path, monkeypatch):
    """另一半场景不能顾此失彼: 整批调用抛异常时, 原有的"保留检查点+抛错"行为不变。"""
    from app.data_providers import registry

    class _BatchFailProvider:
        last_failed_minute_symbols: list[str] = []

        def get_minute(self, chunk, start, end, asset_type, freq="5m"):
            raise RuntimeError("上游 503")

    monkeypatch.setattr(registry, "get_provider", lambda _n: _BatchFailProvider())

    repo = _minute_repo(tmp_path)
    with pytest.raises(PartialSyncError):
        kline_sync.sync_and_persist_minute(["000001.SZ", "600519.SH"], repo, _minute_capset())

    ck = kline_sync._load_minute_checkpoint(repo)
    assert ck is not None and ck["done"] == set(), "整批失败时不得有任何标的被记成完成"


def test_minute_failed_symbol_resumes_on_rerun(tmp_path, monkeypatch):
    """续传闭环: 第一次失败的那只, 第二次重跑必须被重新请求(而不是被 done 跳过)。"""
    from app.data_providers import registry

    provider = _PartialMinuteSymbolFailProvider(fail_symbols={"600519.SH"})
    monkeypatch.setattr(registry, "get_provider", lambda _n: provider)
    repo = _minute_repo(tmp_path)
    with pytest.raises(PartialSyncError):
        kline_sync.sync_and_persist_minute(["000001.SZ", "600519.SH"], repo, _minute_capset())

    ok_provider = _PartialMinuteSymbolFailProvider(fail_symbols=set())
    monkeypatch.setattr(registry, "get_provider", lambda _n: ok_provider)
    written = kline_sync.sync_and_persist_minute(["000001.SZ", "600519.SH"], repo, _minute_capset())

    assert ok_provider.seen_chunks == [["600519.SH"]], \
        f"重跑没有只补失败那只: {ok_provider.seen_chunks}"
    assert written == 1
    assert kline_sync._load_minute_checkpoint(repo) is None, "补齐后检查点该清掉了"


def test_minute_batch_forwards_asset_type(monkeypatch):
    """bug1b: sync_minute_batch 同样此前硬编码 "stock" 传给 provider.get_minute。"""
    from app.data_providers import registry

    received: list[str] = []

    class _RecordingMinuteProvider:
        def get_minute(self, chunk, start, end, asset_type, freq="5m"):
            received.append(asset_type)
            return pl.DataFrame()

    monkeypatch.setattr(registry, "get_provider", lambda _n: _RecordingMinuteProvider())

    sync_minute_batch(["000001.SH"], asset_type="index")
    assert received == ["index"]

    received.clear()
    sync_minute_batch(["000001.SZ"])
    assert received == ["stock"], "默认值必须保持旧行为(stock)"


def test_fetch_minute_single_forwards_asset_type(monkeypatch):
    'bug1b: fetch_minute_single 供 indices.py/funds.py 的 /minute 端点用,'
    import datetime as _dt

    from app.data_providers import registry

    received: list[str] = []

    class _RecordingMinuteProvider:
        def get_minute(self, symbols, start, end, asset_type, freq="5m"):
            received.append(asset_type)
            return pl.DataFrame()

    monkeypatch.setattr(registry, "get_provider", lambda _n: _RecordingMinuteProvider())

    fetch_minute_single("000001.SH", _dt.date(2026, 8, 28), asset_type="index")
    assert received == ["index"]

    received.clear()
    fetch_minute_single("000001.SZ", _dt.date(2026, 8, 28))
    assert received == ["stock"], "默认值必须保持旧行为(stock)"


def test_lhb_uses_atomic_write():
    """lhb 落盘必须原子, 且读损坏要自愈(否则每天失败每天只留一条 WARNING)。"""
    import inspect

    from app.services import lhb_sync
    src = inspect.getsource(lhb_sync.sync_lhb)
    assert "_atomic_write_parquet" in src, "lhb 仍在直接 write_parquet(截断风险)"
    assert ".corrupt" in src, "lhb 读损坏未自愈 → 会每天失败且永不恢复"


def test_adj_factor_uses_atomic_write():
    import inspect

    from app.services import kline_sync
    src = inspect.getsource(kline_sync)
    assert "merged.write_parquet(out)" not in src, "adj_factor 合并仍非原子写"
    assert 'new_data.sort(["symbol", "trade_date"]).write_parquet(out)' not in src, \
        "adj_factor 首次写仍非原子"
