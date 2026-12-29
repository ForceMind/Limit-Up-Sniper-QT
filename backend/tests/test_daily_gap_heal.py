'日K缺口表: 被容忍/上抛的在市缺口必须记下来, 下一次批量同步先补拉, 补不上的持续在体检里报告'

from __future__ import annotations

import types

import polars as pl
import pytest

from app.services import daily_sync_guard as guard
from app.services import data_health as dh
from app.services import kline_sync

SYMS = [f"{i:06d}.SZ" for i in range(200)]


class _Prov:
    def __init__(self, dead=(), no_data=()):
        self.dead, self.no_data = set(dead), set(no_data)
        self.calls = []
        self.last_failed_symbols = []

    def get_daily(self, chunk, start, end, asset_type):
        self.calls.append(list(chunk))
        bad = [s for s in chunk if s in self.dead]
        self.last_failed_symbols = bad
        ok = [s for s in chunk if s not in bad and s not in self.no_data]
        n = len(ok)
        return (
            pl.DataFrame(
                {
                    "symbol": ok,
                    "date": ["2026-10-20"] * n,
                    "open": [1.0] * n,
                    "high": [1.0] * n,
                    "low": [1.0] * n,
                    "close": [1.0] * n,
                    "volume": [1.0] * n,
                    "amount": [1.0] * n,
                }
            )
            if n
            else pl.DataFrame()
        )


class _Repo:
    def __init__(self, tmp_path, live):
        self.live, self.appended = live, []
        self.store = types.SimpleNamespace(data_dir=tmp_path)

    def get_instruments(self):
        return pl.DataFrame({"symbol": self.live})

    def append_daily(self, df):
        self.appended.append(df)

    def register_parquet_view(self, *a, **k):
        pass


_CAPS = types.SimpleNamespace(
    has=lambda cap: True, limits=lambda cap: types.SimpleNamespace(batch=50, rpm=None)
)


@pytest.fixture
def use(monkeypatch):
    monkeypatch.setattr(guard.time, "sleep", lambda s: None)

    def _use(prov):
        monkeypatch.setattr("app.data_providers.registry.get_provider", lambda *_a, **_k: prov)

    return _use


def _sync(repo):
    return kline_sync.sync_and_persist_daily_batch(SYMS, repo, _CAPS)


def test_tolerated_gap_is_recorded_with_since_day(use, tmp_path):
    use(_Prov(dead=SYMS[:3] + SYMS[150:]))
    repo = _Repo(tmp_path, SYMS[:150])
    _sync(repo)
    gaps = guard.load_gaps(tmp_path)
    assert set(gaps) == set(SYMS[:3]), "只有在市失败标的进缺口表, 退市代码不进"
    assert all(g["attempts"] == 0 and len(g["since"]) == 10 for g in gaps.values())


def test_gap_is_recorded_even_when_sync_raises(use, tmp_path):
    use(_Prov(dead=SYMS[100:150] + SYMS[150:]))
    repo = _Repo(tmp_path, SYMS[:150])
    with pytest.raises(kline_sync.PartialSyncError):
        _sync(repo)
    assert set(guard.load_gaps(tmp_path)) == set(SYMS[100:150])


def test_next_bulk_sync_heals_gaps_and_clears_table(use, tmp_path):
    use(_Prov(dead=SYMS[:3] + SYMS[150:]))
    repo = _Repo(tmp_path, SYMS[:150])
    _sync(repo)
    prov2 = _Prov(dead=SYMS[150:])
    use(prov2)
    repo2 = _Repo(tmp_path, SYMS[:150])
    _sync(repo2)
    assert guard.load_gaps(tmp_path) == {}
    assert not (tmp_path / guard.GAP_FILE).exists(), "补完后不留空文件"
    healed = pl.concat(repo2.appended)
    assert set(SYMS[:3]) <= set(healed["symbol"].to_list())
    assert [c for c in prov2.calls if set(c) == set(SYMS[:3])], "缺口标的必须被单独请求"


def test_no_data_symbol_counts_as_healed_not_failed(use, tmp_path):
    guard.record_gaps(tmp_path, [SYMS[0]], __import__("datetime").date(2026, 10, 19))
    use(_Prov(no_data=[SYMS[0]]))
    out = guard.heal_gaps(
        _Repo(tmp_path, SYMS),
        _Prov(no_data=[SYMS[0]]),
        50,
        __import__("datetime").datetime(2026, 10, 20),
    )
    assert out["healed"] == 1 and guard.load_gaps(tmp_path) == {}


def test_persistent_failure_retries_once_a_day_after_max_attempts_and_stays_visible(tmp_path):
    from datetime import date, datetime

    guard.record_gaps(tmp_path, [SYMS[0]], date(2026, 10, 19))
    prov = _Prov(dead=[SYMS[0]])
    for _ in range(guard.MAX_GAP_ATTEMPTS):
        guard.heal_gaps(_Repo(tmp_path, SYMS), prov, 50, datetime(2026, 10, 20))
    assert guard.load_gaps(tmp_path)[SYMS[0]]["attempts"] == guard.MAX_GAP_ATTEMPTS
    n = len(prov.calls)
    out = guard.heal_gaps(_Repo(tmp_path, SYMS), prov, 50, datetime(2026, 10, 20))
    assert len(prov.calls) == n and out["skipped"] == 1, "累计失败满额后当天不再请求, 但仍留在表里"
    item = dh._check_gaps(tmp_path)
    assert (
        item["status"] == dh.DEGRADED
        and "每天只重试一次" in item["reason"]
        and SYMS[0] in item["reason"]
    )


def test_small_manual_batches_neither_record_nor_heal(use, tmp_path):
    guard.record_gaps(tmp_path, ["999999.SZ"], __import__("datetime").date(2026, 10, 19))
    prov = _Prov(dead=["000001.SZ"])
    use(prov)
    with pytest.raises(kline_sync.PartialSyncError):
        kline_sync.sync_and_persist_daily_batch(
            ["000001.SZ", "000002.SZ"], _Repo(tmp_path, []), _CAPS
        )
    assert set(guard.load_gaps(tmp_path)) == {"999999.SZ"}, "小批手动调用不动缺口表"
    assert all("999999.SZ" not in c for c in prov.calls)


def test_heal_never_breaks_the_pipeline_on_corrupt_table(tmp_path):
    from datetime import datetime

    (tmp_path / guard.GAP_FILE).write_text("{坏的json", encoding="utf-8")
    out = guard.heal_gaps(_Repo(tmp_path, SYMS), _Prov(), 50, datetime(2026, 10, 20))
    assert out["healed"] == 0


def test_health_item_reports_pending_gaps_and_clears(tmp_path):
    from datetime import date

    assert dh._check_gaps(tmp_path)["status"] == dh.OK
    guard.record_gaps(tmp_path, [SYMS[1], SYMS[0]], date(2026, 10, 19))
    it = dh._check_gaps(tmp_path)
    assert it["status"] == dh.DEGRADED and "2 只" in it["reason"] and it["as_of"] == "2026-10-19"


def test_inactive_symbols_are_never_requested(use, tmp_path):
    """必盈对退市/未上市代码回 503(不是 404), 连续失败会打开熔断器连带短路邻近标的 —— 不在在市维表的代码不许发请求。"""
    prov = _Prov()
    use(prov)
    repo = _Repo(tmp_path, SYMS[:150])
    kline_sync.sync_and_persist_daily_batch(SYMS, repo, _CAPS)
    requested = {s for chunk in prov.calls for s in chunk}
    assert requested == set(SYMS[:150]), "不在在市维表的 50 只一个都不能请求"


def test_small_manual_batches_still_request_everything(use, tmp_path):
    prov = _Prov()
    use(prov)
    repo = _Repo(tmp_path, [])
    kline_sync.sync_and_persist_daily_batch(["000001.SZ", "000002.SZ"], repo, _CAPS)
    assert {s for c in prov.calls for s in c} == {"000001.SZ", "000002.SZ"}


def test_live_only_drops_inactive_and_fails_open_when_table_unreadable(tmp_path):
    repo = _Repo(tmp_path, SYMS[:150])
    assert guard.live_only(SYMS, repo) == SYMS[:150], "不在在市维表的 50 只被剔除, 顺序保持"

    class _Bad:
        def get_instruments(self):
            raise RuntimeError("boom")

    assert guard.live_only(SYMS, _Bad()) == SYMS, "维表读不到时原样返回, 不乱剔除"
    assert guard.live_only(SYMS, _Repo(tmp_path, [])) == SYMS, "维表为空同理"


class _DuckRepo(_Repo):
    """带 kline_daily 的仓库桩: have 是本地已有日K行的代码。"""

    def __init__(self, tmp_path, live, have):
        super().__init__(tmp_path, live)
        import duckdb

        self._c = duckdb.connect(":memory:")
        self._c.execute("CREATE TABLE kline_daily(symbol VARCHAR, date VARCHAR)")
        if have:
            self._c.executemany(
                "INSERT INTO kline_daily VALUES (?, '2026-10-19')", [(h,) for h in have]
            )

    def execute_all(self, sql, params=None):
        return self._c.execute(sql, params or []).fetchall()


def test_never_listed_symbol_is_tried_once_not_retried_not_failed_and_noted(use, tmp_path):

    prov = _Prov(dead=[SYMS[0], SYMS[1]])
    use(prov)
    repo = _DuckRepo(
        tmp_path, SYMS[:150], have=SYMS[1:150]
    )
    kline_sync.sync_and_persist_daily_batch(SYMS, repo, _CAPS)
    first = sum(1 for c in prov.calls if SYMS[0] in c)
    assert first == 1, f"疑似未上市的只能请求一次, 实际 {first} 次"
    assert sum(1 for c in prov.calls if SYMS[1] in c) >= 2, "有历史的失败标的照旧进重试轮次"
    gaps = guard.load_gaps(tmp_path)
    assert SYMS[0] not in gaps and SYMS[1] in gaps
    assert SYMS[0] in guard.load_pending(tmp_path)


def test_given_up_gap_is_retried_next_day_and_healed_when_stock_has_listed(tmp_path):

    from datetime import date, datetime

    guard.record_gaps(tmp_path, [SYMS[0]], date(2026, 10, 22))
    g = guard.load_gaps(tmp_path)
    g[SYMS[0]].update(attempts=guard.MAX_GAP_ATTEMPTS, last="2026-10-24")
    guard._save_gaps(tmp_path, g)
    prov = _Prov()
    same_day = guard.heal_gaps(
        _Repo(tmp_path, SYMS), prov, 50, datetime(2026, 10, 26), today=date(2026, 10, 24)
    )
    assert same_day["skipped"] == 1 and not prov.calls, "同一天已试过, 不重复请求"
    out = guard.heal_gaps(
        _Repo(tmp_path, SYMS), prov, 50, datetime(2026, 10, 26), today=date(2026, 10, 26)
    )
    assert out["healed"] == 1 and guard.load_gaps(tmp_path) == {}, (
        "次日必须再试一次, 补上后移出缺口表"
    )


def test_heal_drops_never_listed_symbol_from_gap_table_instead_of_counting_failures(tmp_path):
    from datetime import date, datetime

    guard.record_gaps(tmp_path, [SYMS[0]], date(2026, 10, 22))
    repo = _DuckRepo(tmp_path, SYMS, have=[])
    out = guard.heal_gaps(
        repo, _Prov(dead=[SYMS[0]]), 50, datetime(2026, 10, 26), today=date(2026, 10, 26)
    )
    assert guard.load_gaps(tmp_path) == {} and out["still_failed"] == 0
    assert SYMS[0] in guard.load_pending(tmp_path, today=date(2026, 10, 26))


def test_no_history_fails_safe_when_table_unreadable():
    class _Bad:
        def execute_all(self, *a, **k):
            raise RuntimeError("boom")

    assert guard.no_history(_Bad(), ["000001"]) == set(), "读不到就不做'未上市'判断, 宁可按失败处理"


def test_health_lists_pending_listing_without_alarming(tmp_path):
    from datetime import date

    assert dh._check_gaps(tmp_path)["status"] == dh.OK
    guard.record_pending(tmp_path, ["001381"], today=date.today())
    it = dh._check_gaps(tmp_path)
    assert it["status"] == dh.OK and "疑似未上市" in it["reason"] and "001381" in it["reason"], (
        "只提示, 不算异常"
    )
    guard.record_gaps(tmp_path, ["600000"], date(2026, 10, 24))
    it = dh._check_gaps(tmp_path)
    assert it["status"] == dh.DEGRADED and "疑似未上市" in it["reason"]
