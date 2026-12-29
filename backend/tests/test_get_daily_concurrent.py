'get_daily 并发拉取回归测试(管道提速)'
from __future__ import annotations


def _mk(monkeypatch):
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()


    def fake_history(bsym, level, st, et, fq="n", **_kw):
        return [{"t": "2026-07-08", "o": 1.0, "h": 2.0, "l": 0.5,
                 "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)
    return p


def test_get_daily_concurrent_all_fetched(monkeypatch):
    p = _mk(monkeypatch)
    df = p.get_daily(["000001.SZ", "600519.SH", "300750.SZ"], None, None, "stock")
    assert df.height == 3
    assert set(df["symbol"].to_list()) == {"000001", "600519", "300750"}


def test_get_daily_index_keeps_suffix(monkeypatch):
    p = _mk(monkeypatch)
    di = p.get_daily(["000001.SH"], None, None, "index")
    assert di["symbol"].to_list() == ["000001.SH"]


def test_get_minute_index_keeps_suffix_and_labels_asset_type(monkeypatch):
    'bug1b: get_minute 之前无论 asset_type 传什么都硬砍后缀+硬写 asset_type="stock"'
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()

    def fake_history(bsym, level, st, et, fq="n", **_kw):
        return [{"t": "2026-07-08 09:35:00", "o": 1.0, "h": 2.0, "l": 0.5,
                 "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)

    di = p.get_minute(["000001.SH"], None, None, "index", freq="5m")
    assert di["symbol"].to_list() == ["000001.SH"], "指数分钟K丢了后缀, 会撞平安银行(000001.SZ)"
    assert di["asset_type"].to_list() == ["index"], "asset_type 被硬写成了 stock"

    stock_df = p.get_minute(["000001.SZ"], None, None, "stock", freq="5m")
    assert stock_df["symbol"].to_list() == ["000001"]
    assert stock_df["asset_type"].to_list() == ["stock"]


def test_get_minute_single_symbol_failure_is_tracked(monkeypatch):
    'bug2 的分钟K同款: 批内单标因上游异常失败, 之前和"真实无数据"一样悄悄变成 0 行'
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()

    def fake_history(bsym, level, st, et, fq="n", raise_on_error=False, **_kw):
        if bsym == "600519.SH":
            if raise_on_error:
                raise RuntimeError("必盈超时")
            return []
        return [{"t": "2026-07-08 09:35:00", "o": 1.0, "h": 2.0, "l": 0.5,
                 "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)

    df = p.get_minute(["000001.SZ", "600519.SH"], None, None, "stock", freq="5m")
    assert df["symbol"].to_list() == ["000001"], "失败标的不该出现在结果里"
    assert p.last_failed_minute_symbols == ["600519.SH"], "get_minute 必须留痕具体哪只失败"


def test_get_minute_empty_result_is_not_failure(monkeypatch):
    """反向: 请求成功但该标的真的没数据(停牌/次新), 不得被误记成失败。

    否则每天大批停牌股都会顶着"失败"把检查点钉死, 分钟K同步再也无法收敛。
    """
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()

    def fake_history(bsym, level, st, et, fq="n", raise_on_error=False, **_kw):
        return [] if bsym == "600519.SH" else [
            {"t": "2026-07-08 09:35:00", "o": 1.0, "h": 2.0, "l": 0.5,
             "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)

    df = p.get_minute(["000001.SZ", "600519.SH"], None, None, "stock", freq="5m")
    assert df["symbol"].to_list() == ["000001"]
    assert p.last_failed_minute_symbols == [], "真实无数据被误判成失败 → 检查点永不清"


def test_get_minute_failed_list_does_not_pollute_daily(monkeypatch):
    '同一 provider 实例上交替调用时, 分钟失败清单不得覆盖日K的 last_failed_symbols'
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()

    def fake_history(bsym, level, st, et, fq="n", raise_on_error=False, **_kw):
        if bsym == "600519.SH" and raise_on_error:
            raise RuntimeError("必盈超时")
        if bsym == "600519.SH":
            return []
        t = "2026-07-08" if level == "d" else "2026-07-08 09:35:00"
        return [{"t": t, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)

    p.get_daily(["000001.SZ", "600519.SH"], None, None, "stock")
    assert p.last_failed_symbols == ["600519.SH"]

    p.get_minute(["000001.SZ"], None, None, "stock", freq="5m")
    assert p.last_failed_symbols == ["600519.SH"], "日K失败清单被分钟K调用覆盖了"
    assert p.last_failed_minute_symbols == []


def test_get_daily_single_symbol_failure_is_tracked(monkeypatch):
    'bug2: 批次内单标的因上游异常失败时, 之前和"真实无数据"完全一样悄悄变成 0 行'
    from app.data_providers import biying_provider as bp
    p = bp.BiyingProvider()

    def fake_history(bsym, level, st, et, fq="n", raise_on_error=False, **_kw):
        if bsym == "600519.SH":
            if raise_on_error:
                raise RuntimeError("必盈超时")
            return []
        return [{"t": "2026-07-08", "o": 1.0, "h": 2.0, "l": 0.5,
                 "c": 1.5, "v": 100, "a": 150}]

    monkeypatch.setattr(p, "_history", fake_history)

    df = p.get_daily(["000001.SZ", "600519.SH"], None, None, "stock")
    assert df["symbol"].to_list() == ["000001"], "失败标的不该出现在结果里"
    assert p.last_failed_symbols == ["600519.SH"], "get_daily 必须留痕具体哪只失败"
