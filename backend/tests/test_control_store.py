"""控制面SQLite双写(架构里程碑第4步·方案B第1步): 影子写+唯一约束+一致性报告。"""
import json
from pathlib import Path

import pytest

from app.services import control_store as cs
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _reset_conn():
    '连接缓存按 tmp_path 隔离(否则跨测试串DB)'
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


def test_get_conn_isolated_by_data_dir(tmp_path):

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    conn_a = cs.get_conn(dir_a)
    conn_b = cs.get_conn(dir_b)
    assert conn_a is not None and conn_b is not None
    assert conn_a is not conn_b, "两个不同 data_dir 拿到了同一个连接对象(记忆化没按 data_dir 隔离)"


    conn_a.execute("INSERT INTO run_markers(model_id, trade_date) VALUES('mkA','2026-08-31')")
    conn_a.commit()
    n_in_b = conn_b.execute(
        "SELECT COUNT(*) FROM run_markers WHERE model_id='mkA'").fetchone()[0]
    assert n_in_b == 0, "写进 A 的库却能在 B 的连接里查到, 说明两者其实是同一份连接/文件"


    assert cs.get_conn(dir_a) is conn_a


def test_get_conn_failure_does_not_disable_other_data_dirs(tmp_path, monkeypatch):

    import sqlite3

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()

    real_connect = sqlite3.connect

    def boom_for_a(path, *a, **kw):
        if str(dir_a) in str(path):
            raise RuntimeError("模拟目录A建连失败(权限/磁盘故障)")
        return real_connect(path, *a, **kw)

    monkeypatch.setattr(sqlite3, "connect", boom_for_a)

    assert cs.get_conn(dir_a) is None, "目录A应按预期失败(测试构造有问题)"
    assert cs.get_conn(dir_b) is not None, (
        "目录A的建连失败传染给了健康目录B —— _enabled 没有按 data_dir 隔离")


class _FakeClock:
    """可推进的假单调时钟, 让退避窗口测试不用真的等 300 秒。"""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def _break_connect_for(monkeypatch, bad_dir):
    """让 sqlite3.connect 对 bad_dir 报错, 其余目录走真实连接。返回调用计数器。"""
    import sqlite3

    real_connect = sqlite3.connect
    calls = {"n": 0}

    def boom(path, *a, **kw):
        if str(bad_dir) in str(path):
            calls["n"] += 1
            raise RuntimeError("模拟目录建连失败(权限/磁盘故障)")
        return real_connect(path, *a, **kw)

    monkeypatch.setattr(sqlite3, "connect", boom)
    return calls


def test_get_conn_stays_disabled_within_backoff_window(tmp_path, monkeypatch):

    clock = _FakeClock()
    monkeypatch.setattr(cs.time, "monotonic", clock)
    bad = tmp_path / "bad"
    bad.mkdir()
    calls = _break_connect_for(monkeypatch, bad)

    assert cs.get_conn(bad) is None
    assert calls["n"] == 1, "第一次失败必须真的尝试过连接"

    clock.advance(cs._RETRY_BACKOFF_SECONDS - 1)
    assert cs.get_conn(bad) is None
    assert calls["n"] == 1, "退避窗口内不该再去碰盘(应在拿锁之前就快速失败)"


def test_get_conn_retries_after_backoff_window_elapses(tmp_path, monkeypatch):
    """窗口过后允许一次探测性重连: 如果这次目录已经恢复, 必须真的连上并清掉失败标记
    (下次调用直接命中 `_conns` 缓存, 不再受退避逻辑影响)。"""
    import sqlite3

    clock = _FakeClock()
    monkeypatch.setattr(cs.time, "monotonic", clock)
    target = tmp_path / "recovering"
    target.mkdir()

    real_connect = sqlite3.connect
    broken = {"on": True}

    def flaky(path, *a, **kw):
        if str(target) in str(path) and broken["on"]:
            raise RuntimeError("模拟一次性故障")
        return real_connect(path, *a, **kw)

    monkeypatch.setattr(sqlite3, "connect", flaky)

    assert cs.get_conn(target) is None, "第一次应按预期失败"
    key = cs._cache_key(target)
    assert isinstance(cs._enabled.get(key), float), "真实失败必须记时间戳, 不是 False"

    broken["on"] = False
    clock.advance(cs._RETRY_BACKOFF_SECONDS + 1)
    conn = cs.get_conn(target)
    assert conn is not None, "退避窗口过后应该允许重新探测并成功"
    assert cs._enabled.get(key) is None, "重连成功后必须清掉失败标记"
    assert cs.get_conn(target) is conn, "恢复后应命中 _conns 缓存, 不重复建连"


def test_get_conn_retry_failure_resets_backoff_clock(tmp_path, monkeypatch):
    """窗口过后探测一次仍然失败(目录还是坏的): 不能当成"已恢复", 必须刷新时间戳
    重新进入一整轮退避窗口 —— 不会因为探测失败就退化成"以后每次调用都重试"。"""
    clock = _FakeClock()
    monkeypatch.setattr(cs.time, "monotonic", clock)
    bad = tmp_path / "still-bad"
    bad.mkdir()
    calls = _break_connect_for(monkeypatch, bad)

    assert cs.get_conn(bad) is None
    assert calls["n"] == 1

    clock.advance(cs._RETRY_BACKOFF_SECONDS + 1)
    assert cs.get_conn(bad) is None
    assert calls["n"] == 2, "窗口过后应该探测一次(哪怕又失败)"

    clock.advance(1)
    assert cs.get_conn(bad) is None
    assert calls["n"] == 2, "探测失败必须重新计时, 不能刚失败又立刻允许下一次探测"


def _flaky_operational_error(monkeypatch, target, fail_times: int):
    """让 sqlite3.connect 对 target 连续报 `fail_times` 次 OperationalError,
    之后正常连接。返回调用计数器。"""
    import sqlite3

    real_connect = sqlite3.connect
    calls = {"n": 0}

    def flaky(path, *a, **kw):
        if str(target) in str(path):
            calls["n"] += 1
            if calls["n"] <= fail_times:
                raise sqlite3.OperationalError("database is locked")
        return real_connect(path, *a, **kw)

    monkeypatch.setattr(sqlite3, "connect", flaky)
    return calls


def test_get_conn_retries_transient_operational_error_without_backoff(tmp_path, monkeypatch):
    """冷启动竞态是暂态: 前几次 OperationalError 原地快速重试就该成功, 不能
    直接判"这个目录坏了"进 300 秒长退避——那会把几十毫秒的抖动放大成 5 分钟
    的影子写中断。"""
    target = tmp_path / "cold"
    target.mkdir()
    calls = _flaky_operational_error(monkeypatch, target, fail_times=cs._COLD_START_RETRIES - 1)

    conn = cs.get_conn(target)
    assert conn is not None, "冷启动重试次数内应该成功, 不该放弃"
    assert calls["n"] == cs._COLD_START_RETRIES, "应该刚好重试到成功为止"
    key = cs._cache_key(target)
    assert cs._enabled.get(key) is None, "冷启动重试成功不该留下退避标记"


def test_get_conn_falls_back_to_backoff_when_cold_start_retries_exhausted(tmp_path, monkeypatch):
    """如果重试次数内一直失败(不是抖动, 是真坏了), 必须老老实实进入 300 秒
    长退避, 不能无限重试卡死请求线程。"""
    target = tmp_path / "reallybad"
    target.mkdir()
    calls = _flaky_operational_error(monkeypatch, target, fail_times=cs._COLD_START_RETRIES + 10)

    assert cs.get_conn(target) is None
    assert calls["n"] == cs._COLD_START_RETRIES, "耗尽冷启动重试次数后应该停手, 不再多试"
    key = cs._cache_key(target)
    assert isinstance(cs._enabled.get(key), float), "重试耗尽后应转入正常的300秒退避记账"


def test_mutation_single_attempt_would_fail_on_transient_lock(tmp_path, monkeypatch):
    """变异: 把冷启动重试次数打回1(等价于本轮修复前"只试一次就放弃") → 上面
    那个"重试几次就成功"的场景必须重新变成失败, 证明用例测到了这次修复的点子上。"""
    target = tmp_path / "cold2"
    target.mkdir()
    calls = _flaky_operational_error(monkeypatch, target, fail_times=1)

    monkeypatch.setattr(cs, "_COLD_START_RETRIES", 1)
    assert cs.get_conn(target) is None, "还原的修复前行为(只试1次)必须复现失败, 否则本用例没测到点子上"

    cs._enabled.pop(cs._cache_key(target), None)
    calls["n"] = 0
    monkeypatch.setattr(cs, "_COLD_START_RETRIES", 4)
    assert cs.get_conn(target) is not None, "修复后的真实重试次数必须扛住这次瞬时抖动"


def test_hard_disabled_state_never_retries_regardless_of_clock(tmp_path, monkeypatch):
    '`False`(测试专用硬阻断)与真实失败的时间戳是两种状态, 不能被退避逻辑混同:'
    clock = _FakeClock()
    monkeypatch.setattr(cs.time, "monotonic", clock)
    key = cs._cache_key(tmp_path)
    monkeypatch.setattr(cs, "_enabled", {key: False})

    clock.advance(cs._RETRY_BACKOFF_SECONDS * 100)
    assert cs.get_conn(tmp_path) is None, "硬阻断状态不该被退避窗口过期解除"


def test_shadow_trade_and_unique(tmp_path):
    """成交影子写 + (account_id, source_action_id)唯一约束防重复。"""
    rec = {"date": "2026-07-28", "side": "BUY", "code": "600000", "name": "浦发",
           "price": 10.0, "qty": 1000, "amount": 10000.0, "fee": 5.0,
           "source_action_id": "aid1", "buy_weight": 0.03}
    assert cs.shadow_trade(tmp_path, "model_x", rec) is True
    assert cs.shadow_trade(tmp_path, "model_x", rec) is False
    c = cs.get_conn(tmp_path)
    row = c.execute("SELECT side, code, qty, meta_json FROM trades").fetchone()
    assert row[0] == "BUY" and row[1] == "600000" and row[2] == 1000
    assert json.loads(row[3])["buy_weight"] == 0.03


def test_shadow_action_and_marker_unique(tmp_path):
    a = {"date": "2026-07-28", "side": "SELL", "code": "000001", "price": 9.9,
         "qty": 500, "action_id": "act1"}
    assert cs.shadow_action(tmp_path, "m1", a) is True
    assert cs.shadow_action(tmp_path, "m1", a) is False
    assert cs.shadow_run_marker(tmp_path, "m1", "2026-07-28") is True
    assert cs.shadow_run_marker(tmp_path, "m1", "2026-07-28") is False


def test_paper_account_writes_shadow(tmp_path):
    """真实买卖路径自动影子写(挂载点验证), 且不影响返回值。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_sh")
    r = acc.buy("600000", 10.0, 1000, name="浦发", source_action_id="s1")
    assert r["status"] == "ok"
    c = cs.get_conn(tmp_path)
    n = c.execute("SELECT COUNT(*) FROM trades WHERE account_id='model_sh'").fetchone()[0]
    assert n == 1


def test_consistency_report(tmp_path):
    """一致性报告: 双写后 file==db。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_cr")
    acc.buy("600000", 10.0, 1000, source_action_id="c1")
    acc.buy("000001", 12.0, 500, source_action_id="c2")
    rep = cs.consistency_report(tmp_path)
    assert rep["status"] == "ok"
    assert rep["accounts"]["model_cr"] == {"file": 2, "db": 2, "match": True}
    assert rep["all_match"] is True


def test_shadow_fail_open(tmp_path, monkeypatch):
    """影子写异常绝不阻断交易(fail-open)。"""
    monkeypatch.setattr(cs, "get_conn", lambda dd: (_ for _ in ()).throw(RuntimeError("db down")))
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_fo")
    r = acc.buy("600000", 10.0, 1000, source_action_id="f1")
    assert r["status"] == "ok"


def test_backfill_from_files(tmp_path):
    """历史回填: 文件既有数据灌进影子库后 all_match; 幂等可重跑。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_bf")
    acc.buy("600000", 10.0, 1000, source_action_id="b1")
    acc.buy("000001", 12.0, 500, source_action_id="b2")

    c = cs.get_conn(tmp_path)
    c.execute("DELETE FROM trades")
    c.commit()
    assert cs.consistency_report(tmp_path)["all_match"] is False
    r = cs.backfill_from_files(tmp_path)
    assert r["status"] == "ok" and r["backfilled"]["trades"] == 2
    assert cs.consistency_report(tmp_path)["all_match"] is True
    r2 = cs.backfill_from_files(tmp_path)


    assert r2["backfilled"]["trades"] == 2
    assert cs.consistency_report(tmp_path)["all_match"] is True


def _trading_days_back(n: int, end=None) -> list:
    """从 end(默认今日)往回取 n 个连续交易日, 由近及远。"""
    from datetime import date, timedelta

    from app.services.trade_calendar import is_trading_day
    d = end or date.today()
    out = []
    for _ in range(n):
        out.append(d)
        p = d - timedelta(days=1)
        for _ in range(30):
            if is_trading_day(p):
                break
            p -= timedelta(days=1)
        d = p
    return out


def _seed_log(data_dir, dates, all_match=True) -> None:
    """直接种巡检日志(测 _match_streak 的真实解析逻辑, 不依赖 wall-clock)。"""
    import json as _json
    p = Path(data_dir) / "control_consistency_log.jsonl"
    with p.open("a", encoding="utf-8") as f:
        for d in sorted(dates):
            f.write(_json.dumps({"date": d.isoformat(), "status": "ok",
                                 "all_match": all_match}) + "\n")


def test_daily_check_and_streak(tmp_path):
    '每日巡检: 落日志 + 连续通过**交易日**数(切读门槛判据)'
    import json as _json
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_dc")
    acc.buy("600000", 10.0, 1000, source_action_id="d1")
    r1 = cs.daily_check(tmp_path)
    assert r1["all_match"] is True and r1["streak"] == 1
    r2 = cs.daily_check(tmp_path)
    assert r2["streak"] == 1, "同一天重复巡检不得累加(观察期是天数不是调用次数)"

    _seed_log(tmp_path, _trading_days_back(3)[1:])
    assert cs.daily_check(tmp_path)["streak"] == 3

    c = cs.get_conn(tmp_path)
    c.execute("DELETE FROM trades")
    c.commit()
    r3 = cs.daily_check(tmp_path)
    assert r3["all_match"] is False and r3["streak"] == 0
    log = (tmp_path / "control_consistency_log.jsonl").read_text(encoding="utf-8")
    assert _json.loads(log.splitlines()[-1])["all_match"] is False


def test_min_streak_has_server_side_floor(tmp_path, monkeypatch):
    """min_streak=0 曾能一条 curl 绕过整个观察期(影子库空+当场不一致也照切)。"""
    store = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    r = cs.set_read_enabled(tmp_path, True, min_streak=0)
    assert r.get("refused") is True and r["min_streak"] >= cs.MIN_STREAK_FLOOR
    assert cs.read_enabled(tmp_path) is False


def test_switch_rechecks_consistency_live(tmp_path, monkeypatch):
    """历史日志通过 ≠ 此刻一致: 切读前必须实时复核。"""
    store = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_rc")
    acc.buy("600000", 10.0, 1000, source_action_id="rc1")
    cs.daily_check(tmp_path)
    _seed_log(tmp_path, _trading_days_back(3)[1:])
    assert cs._match_streak(tmp_path) >= 3
    c = cs.get_conn(tmp_path)
    c.execute("DELETE FROM trades")
    c.commit()
    r = cs.set_read_enabled(tmp_path, True, min_streak=3)
    assert r.get("refused") is True and "实时复核" in r["note"]
    assert cs.read_enabled(tmp_path) is False


def test_streak_requires_consecutive_trading_days(tmp_path):
    '日期跳空不算连续'
    from datetime import date
    _seed_log(tmp_path, [date(2026, 1, 5), date(2026, 4, 10), date(2026, 7, 1)])
    assert cs._match_streak(tmp_path) == 1, "跨月的3条记录只能算最近那1天"


def test_streak_day_fails_if_any_check_that_day_failed(tmp_path):
    """同日多次巡检, 只要有一次不一致, 该日即判失败(不能被后一次成功掩盖)。"""
    import json as _json
    days = _trading_days_back(2)
    p = Path(tmp_path) / "control_consistency_log.jsonl"
    with p.open("a", encoding="utf-8") as f:
        f.write(_json.dumps({"date": days[1].isoformat(), "all_match": True}) + "\n")
        f.write(_json.dumps({"date": days[0].isoformat(), "all_match": False}) + "\n")
        f.write(_json.dumps({"date": days[0].isoformat(), "all_match": True}) + "\n")
    assert cs._match_streak(tmp_path) == 0


def test_tampered_trade_content_is_detected(tmp_path):
    """条数不变但字段被改 —— 原实现照样 all_match=True。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_tp")
    acc.buy("600000", 10.0, 1000, source_action_id="t1")
    assert cs.consistency_report(tmp_path)["all_match"] is True
    c = cs.get_conn(tmp_path)
    c.execute("UPDATE trades SET price=999.0")
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is False and "model_tp" in rep["mismatch"]


def test_trade_reason_time_meta_drift_is_detected(tmp_path):

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_meta")
    acc.buy("600000", 10.0, 1000, source_action_id="tm1",
            at_time="11:08:00", meta={"buy_weight": 0.03})
    assert cs.consistency_report(tmp_path)["all_match"] is True

    c = cs.get_conn(tmp_path)
    row = c.execute("SELECT meta_json FROM trades WHERE source_action_id='tm1'").fetchone()
    meta = json.loads(row[0])
    assert meta["time"] == "11:08:00" and meta["buy_weight"] == 0.03
    meta["time"] = "14:55:00"
    c.execute("UPDATE trades SET meta_json=? WHERE source_action_id='tm1'",
              (json.dumps(meta, ensure_ascii=False),))
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is False and "model_meta" in rep["mismatch"], \
        "meta_json(time)漂移没被抓到 —— 9字段窄指纹的老bug又回来了"


def test_mutation_narrow_trade_fp_would_miss_meta_drift(tmp_path):
    """变异: 把 `_trade_fp` 打回本轮修复前的 9 字段窄版本 → 上面那条 meta 漂移
    必须重新变成漏检(all_match 假绿), 证明新用例真的测到了这次修复的点子上,
    不是凑巧通过。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_meta2")
    acc.buy("600000", 10.0, 1000, source_action_id="tm2", at_time="11:08:00")
    c = cs.get_conn(tmp_path)
    row = c.execute("SELECT meta_json FROM trades WHERE source_action_id='tm2'").fetchone()
    meta = json.loads(row[0])
    meta["time"] = "14:55:00"
    c.execute("UPDATE trades SET meta_json=? WHERE source_action_id='tm2'",
              (json.dumps(meta, ensure_ascii=False),))
    c.commit()

    def _pre_fix_trade_fp(r: dict) -> tuple:
        return (str(r.get("date") or ""), str(r.get("side") or ""), str(r.get("code") or ""),
                cs._q(r.get("price")), int(r.get("qty") or 0), cs._q(r.get("amount"), 2),
                cs._q(r.get("fee")), cs._q(r.get("realized_pnl")),
                str(r.get("source_action_id") or ""))

    orig = cs._trade_fp
    try:
        cs._trade_fp = _pre_fix_trade_fp
        pre_fix_rep = cs.consistency_report(tmp_path)
        assert pre_fix_rep["all_match"] is True, \
            "还原的修复前实现必须复现假绿, 否则本用例没测到点子上"
    finally:
        cs._trade_fp = orig

    post_fix_rep = cs.consistency_report(tmp_path)
    assert post_fix_rep["all_match"] is False, "修复后的真实实现必须挡住这个假绿"


def test_db_only_orphan_account_is_detected(tmp_path):
    """DB 有、文件没有的幽灵账户 —— 原实现以文件为循环驱动, 永远枚举不到。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_or")
    acc.buy("600000", 10.0, 1000, source_action_id="o1")
    c = cs.get_conn(tmp_path)
    c.execute("INSERT INTO trades(account_id, trade_date, side, code, price, qty)"
              " VALUES('acc_GHOST','2026-07-29','BUY','600001',5.0,100)")
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is False
    assert "acc_GHOST" in rep["accounts"] and rep["accounts"]["acc_GHOST"]["orphan_in_db"]


def test_follow_cursor_drift_is_detected(tmp_path):
    """follows.consumed_ledger_idx 切读后直接决定重复投递/漏投, 必须逐字段比。"""
    import json as _json
    info = {"model_id": "m_A", "account_id": "acc_A",
            "start_ledger_idx": 0, "consumed_ledger_idx": 5}
    (tmp_path / "follows.json").write_text(_json.dumps({"alice": info}), encoding="utf-8")
    c = cs.get_conn(tmp_path)

    c.execute("INSERT INTO follows(username, model_id, account_id, start_ledger_idx,"
              " consumed_ledger_idx, payload_json) VALUES('alice','m_A','acc_A',0,5,?)",
              (_json.dumps(info, ensure_ascii=False),))
    c.commit()
    assert cs.consistency_report(tmp_path)["follows"]["match"] is True
    c.execute("UPDATE follows SET consumed_ledger_idx=99999")
    c.commit()
    assert cs.consistency_report(tmp_path)["follows"]["match"] is False


def test_outbox_payload_drift_is_detected(tmp_path):
    '⑤ `read_outbox` 切读后返回的是 **payload_json 整个内容**, 而巡检只比'
    from app.services.model_runner import record_action
    record_action(tmp_path, "m_pl", {"date": "2026-07-28", "side": "BUY",
                                     "code": "600000", "price": 10.0, "qty": 1000,
                                     "reason": "涨停回踩", "buy_weight": 0.03,
                                     "action_id": "p1"})
    assert cs.consistency_report(tmp_path)["outbox"]["m_pl"]["match"] is True

    c = cs.get_conn(tmp_path)
    c.execute("UPDATE outbox SET payload_json=? WHERE action_id='p1'",
              (json.dumps({"date": "2026-07-28", "side": "BUY", "code": "600000",
                           "price": 10.0, "qty": 1000, "reason": "篡改的理由",
                           "buy_weight": 0.99, "action_id": "p1"}, ensure_ascii=False),))
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["outbox"]["m_pl"]["match"] is False, "载荷漂移没被抓到"
    assert "outbox:m_pl" in rep["mismatch"] and rep["all_match"] is False


def test_outbox_payload_float_noise_is_not_a_mismatch(tmp_path):
    """反向: 浮点尾差/键序不同不得假报警(载荷要按 `_q` 的口径规范化后再比)。"""
    from app.services.model_runner import record_action
    record_action(tmp_path, "m_nz", {"date": "2026-07-28", "side": "BUY",
                                     "code": "600000", "price": 10.0, "qty": 1000,
                                     "reason": "回踩", "action_id": "n1"})
    c = cs.get_conn(tmp_path)
    c.execute("UPDATE outbox SET payload_json=? WHERE action_id='n1'",
              (json.dumps({"action_id": "n1", "reason": "回踩", "qty": 1000,
                           "price": 10.000000000001, "code": "600000",
                           "side": "BUY", "date": "2026-07-28"}, ensure_ascii=False),))
    c.commit()
    assert cs.consistency_report(tmp_path)["outbox"]["m_nz"]["match"] is True


def test_follow_payload_drift_is_detected(tmp_path):
    """⑤ follows 同源: `read_follows` 返回整个 payload, 巡检原来只比 5 个字段。

    followed_at 之类不在那 5 个字段里的内容漂移, 切读后会**原样进业务**却全程绿灯。
    """
    from app.services.model_runner import save_follows
    save_follows(tmp_path, {"alice": {"model_id": "m_A", "account_id": "acc_A",
                                      "start_ledger_idx": 0, "consumed_ledger_idx": 5,
                                      "followed_at": "2026-07-28T09:00:00+00:00"}})
    assert cs.consistency_report(tmp_path)["follows"]["match"] is True

    c = cs.get_conn(tmp_path)
    c.execute("UPDATE follows SET payload_json=? WHERE username='alice'",
              (json.dumps({"model_id": "m_A", "account_id": "acc_A",
                           "start_ledger_idx": 0, "consumed_ledger_idx": 5,
                           "followed_at": "1999-01-01T00:00:00+00:00"}),))
    c.commit()
    rep = cs.consistency_report(tmp_path)
    assert rep["follows"]["match"] is False, "follows 载荷漂移没被抓到"
    assert "follows" in rep["mismatch"]


def test_backfill_repairs_stale_outbox_payload(tmp_path):
    '载荷进指纹后必须**有得修**: 存量行的旧载荷要能被文件真源覆盖回来'
    from app.services.model_runner import record_action
    record_action(tmp_path, "m_rp", {"date": "2026-07-28", "side": "BUY",
                                     "code": "600000", "price": 10.0, "qty": 1000,
                                     "reason": "真理由", "action_id": "r1"})
    c = cs.get_conn(tmp_path)
    c.execute("UPDATE outbox SET payload_json='{\"action_id\":\"r1\"}'")
    c.commit()
    assert cs.consistency_report(tmp_path)["outbox"]["m_rp"]["match"] is False

    cs.backfill_from_files(tmp_path)
    rep = cs.consistency_report(tmp_path)
    assert rep["outbox"]["m_rp"]["match"] is True, f"回填修不好存量载荷: {rep['mismatch']}"

    cs.backfill_from_files(tmp_path)
    assert cs.consistency_report(tmp_path)["outbox"]["m_rp"] ["db"] == 1


def test_marker_content_drift_is_detected(tmp_path):
    """markers 曾只比全库总数 —— 把某条标记改到别的交易日, 总数不变就照样通过。"""
    import json as _json
    (tmp_path / "model_runs.json").write_text(
        _json.dumps({"m_A": ["2026-07-28"], "m_B": ["2026-07-28"]}), encoding="utf-8")
    c = cs.get_conn(tmp_path)
    c.executemany("INSERT INTO run_markers(model_id, trade_date) VALUES(?,?)",
                  [("m_A", "2026-07-28"), ("m_B", "2026-07-28")])
    c.commit()
    assert cs.consistency_report(tmp_path)["markers"]["match"] is True
    c.execute("UPDATE run_markers SET trade_date='1999-12-31' WHERE model_id='m_B'")
    c.commit()
    assert cs.consistency_report(tmp_path)["markers"]["match"] is False


def test_read_switch_guard_and_rollback(tmp_path, monkeypatch):
    """切读开关: 默认关; 开启需连续N天一致; 关闭无条件即时(可回退)。"""
    store = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    assert cs.read_enabled(tmp_path) is False

    r = cs.set_read_enabled(tmp_path, True, min_streak=3)
    assert r.get("refused") is True and cs.read_enabled(tmp_path) is False

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_rs")
    acc.buy("600000", 10.0, 1000, source_action_id="r1")
    for _ in range(3):
        cs.daily_check(tmp_path)
    assert cs.set_read_enabled(tmp_path, True, min_streak=3).get("refused") is True

    _seed_log(tmp_path, _trading_days_back(3)[1:])
    r2 = cs.set_read_enabled(tmp_path, True, min_streak=3)
    assert r2["read_from_db"] is True and cs.read_enabled(tmp_path) is True

    trades = cs.read_trades(tmp_path, "model_rs")
    assert trades is not None and len(trades) == 1 and trades[0]["code"] == "600000"

    r3 = cs.set_read_enabled(tmp_path, False)
    assert r3["read_from_db"] is False and cs.read_enabled(tmp_path) is False
    assert cs.read_trades(tmp_path, "model_rs") is None


def test_read_switch_end_to_end(tmp_path, monkeypatch):
    """切读端到端: 走真实双写路径造数据 → 一致性通过 → 切读后三消费点走影子库 → 回退。"""
    store = {}
    monkeypatch.setattr("app.services.preferences.load", lambda: dict(store))
    monkeypatch.setattr("app.services.preferences.save", lambda d: store.update(d))
    from app.services.follow_engine import _read_outbox
    from app.services.model_runner import _load_run_markers, _mark_ran, record_action


    record_action(tmp_path, "m_e2e", {"date": "2026-07-28", "side": "BUY",
                                      "code": "600000", "price": 10.0, "qty": 1000})
    _mark_ran(tmp_path, "m_e2e", "2026-07-28")
    r = cs.daily_check(tmp_path)
    assert r["all_match"] is True, f"双写应一致: {r.get('mismatch')}"

    assert len(_read_outbox(tmp_path, "m_e2e")) == 1
    _seed_log(tmp_path, _trading_days_back(3)[1:])
    assert cs.set_read_enabled(tmp_path, True, min_streak=1)["read_from_db"] is True
    ob = _read_outbox(tmp_path, "m_e2e")
    assert len(ob) == 1 and ob[0][0] == 1 and ob[0][1]["code"] == "600000"
    mk = _load_run_markers(tmp_path)
    assert mk.get("m_e2e") == ["2026-07-28"]
    cs.set_read_enabled(tmp_path, False)
    assert len(_read_outbox(tmp_path, "m_e2e")) == 1


def _write_account(dd, acc_id: str, trades: list[dict]) -> None:
    import json
    p = dd / "paper"
    p.mkdir(parents=True, exist_ok=True)
    (p / f"{acc_id}.json").write_text(
        json.dumps({"cash": 1000, "positions": {}, "trades": trades}, ensure_ascii=False),
        encoding="utf-8")


def test_backfill_idempotent_without_action_id(tmp_path):
    '无 source_action_id 的成交重复回填不能翻倍'
    from app.services import control_store as cs


    _write_account(tmp_path, "model_m_test", [
        {"date": "2026-07-01", "side": "BUY", "code": "600000", "qty": 100,
         "price": 10.0, "amount": 1000.0, "fee": 5.0},
        {"date": "2026-07-02", "side": "SELL", "code": "600000", "qty": 100,
         "price": 11.0, "amount": 1100.0, "fee": 6.0},
    ])
    first = cs.backfill_from_files(tmp_path)
    if first.get("status") == "sqlite_unavailable":
        pytest.skip("sqlite 不可用")
    rep1 = cs.consistency_report(tmp_path)

    cs.backfill_from_files(tmp_path)
    rep2 = cs.consistency_report(tmp_path)

    a1 = rep1["accounts"]["model_m_test"]
    a2 = rep2["accounts"]["model_m_test"]
    assert a1 == a2, f"重复回填改变了结果: {a1} → {a2}"
    assert a2["file"] == a2["db"] == 2, f"应为2条, 实际 file={a2['file']} db={a2['db']}"
    assert a2["match"] is True


def test_backfill_repeated_many_times_stays_consistent(tmp_path):
    """连跑5次仍一致 —— 防"只测两次恰好没暴露"。"""
    from app.services import control_store as cs

    _write_account(tmp_path, "user_x_m_y", [
        {"date": "2026-07-01", "side": "BUY", "code": "000001", "qty": 200,
         "price": 9.0, "amount": 1800.0, "fee": 5.0, "source_action_id": "a1"},
        {"date": "2026-07-02", "side": "BUY", "code": "000002", "qty": 100,
         "price": 8.0, "amount": 800.0, "fee": 5.0},
    ])
    if cs.backfill_from_files(tmp_path).get("status") == "sqlite_unavailable":
        pytest.skip("sqlite 不可用")
    for _ in range(4):
        cs.backfill_from_files(tmp_path)
    rep = cs.consistency_report(tmp_path)
    acc = rep["accounts"]["user_x_m_y"]
    assert acc["db"] == acc["file"] == 2, f"5次回填后 db={acc['db']} file={acc['file']}"
    assert rep["all_match"] is True


def test_backfill_does_not_swallow_concurrent_trade(tmp_path):

    import threading

    acc = PaperAccount(tmp_path, initial_cash=1_000_000.0, account_id="model_race")
    acc.buy("600000", 10.0, 1000, source_action_id="h1")
    acc.buy("000001", 12.0, 500, source_action_id="h2")
    assert cs.consistency_report(tmp_path)["all_match"] is True

    ready, done = threading.Event(), threading.Event()
    real_loads = json.loads
    fired = [False]

    def patched(*a, **kw):
        if (not fired[0]) and threading.current_thread().name == "backfill":
            fired[0] = True
            r = real_loads(*a, **kw)
            ready.set()
            done.wait(2)
            return r
        return real_loads(*a, **kw)

    def live_trade():
        ready.wait(10)
        a2 = PaperAccount(tmp_path, initial_cash=1_000_000.0, account_id="model_race")
        a2.buy("600519", 100.0, 100, source_action_id="live1")
        done.set()

    json.loads = patched
    try:
        tb = threading.Thread(target=cs.backfill_from_files, args=(tmp_path,), name="backfill")
        tl = threading.Thread(target=live_trade, name="live")
        tb.start()
        tl.start()
        tb.join(timeout=30)
        tl.join(timeout=30)
    finally:
        json.loads = real_loads

    c = cs.get_conn(tmp_path)
    n_live = c.execute("SELECT COUNT(*) FROM trades WHERE source_action_id='live1'").fetchone()[0]
    assert n_live == 1, "并发成交的影子行被回填抹掉了"
    rep = cs.consistency_report(tmp_path)
    assert rep["all_match"] is True, f"回填与并发成交分叉: {rep.get('mismatch')}"


def test_backfill_does_not_swallow_concurrent_follow_change(tmp_path):

    import threading
    import time

    from app.services import model_runner as mr

    mr.save_follows(tmp_path, {"alice": {"model_id": "m_A", "account_id": "acc_A",
                                         "start_ledger_idx": 0, "consumed_ledger_idx": 3}})
    assert cs.consistency_report(tmp_path)["follows"]["match"] is True

    ready, done = threading.Event(), threading.Event()
    real_loads = json.loads
    fired, blocked = [False], [None]

    def patched(*a, **kw):

        if (not fired[0]) and threading.current_thread().name == "backfill-follows":
            fired[0] = True
            r = real_loads(*a, **kw)
            ready.set()
            done.wait(2)
            blocked[0] = not done.is_set()
            return r
        return real_loads(*a, **kw)

    def live_follow():
        ready.wait(10)
        with mr._FOLLOW_LOCK:
            fl = mr.load_follows(tmp_path)
            fl["bob"] = {"model_id": "m_B", "account_id": "acc_B",
                         "start_ledger_idx": 0, "consumed_ledger_idx": 0}
            mr.save_follows(tmp_path, fl)
        done.set()

    json.loads = patched
    t0 = time.perf_counter()
    try:
        tb = threading.Thread(target=cs.backfill_from_files, args=(tmp_path,),
                              name="backfill-follows")
        tl = threading.Thread(target=live_follow, name="live")
        tb.start()
        tl.start()
        tb.join(timeout=30)
        tl.join(timeout=30)
    finally:
        json.loads = real_loads
    elapsed = time.perf_counter() - t0

    c = cs.get_conn(tmp_path)
    n_bob = c.execute("SELECT COUNT(*) FROM follows WHERE username='bob'").fetchone()[0]
    assert n_bob == 1, "并发跟随变更的影子行被回填抹掉了"
    rep = cs.consistency_report(tmp_path)
    assert rep["follows"]["match"] is True, f"回填与并发跟随变更分叉: {rep['follows']}"
    assert rep["all_match"] is True, f"{rep.get('mismatch')}"
    assert blocked[0] is True, (
        f"并发跟随变更没有被跟随锁挡住(窗口内 {elapsed:.2f}s 就完成了)—— "
        "说明回填仍在锁外读文件, 数据碰巧对上只是时序运气")


def test_backfill_skips_follows_when_lock_busy(tmp_path, monkeypatch):
    '拿不到跟随锁 → 跳过 follows 回填并如实上报, **绝不把跟随写入卡死**'
    import threading
    import time

    from app.services import model_runner as mr

    mr.save_follows(tmp_path, {"alice": {"model_id": "m_A", "account_id": "acc_A",
                                         "start_ledger_idx": 0, "consumed_ledger_idx": 3}})
    monkeypatch.setattr(cs, "_FOLLOW_LOCK_TIMEOUT_S", 0.2)

    held, release = threading.Event(), threading.Event()

    def holder():
        with mr._FOLLOW_LOCK:
            held.set()
            release.wait(10)

    th = threading.Thread(target=holder, name="follow-holder")
    th.start()
    assert held.wait(5)
    t0 = time.perf_counter()
    try:
        r = cs.backfill_from_files(tmp_path)
    finally:
        release.set()
        th.join(timeout=5)
    elapsed = time.perf_counter() - t0

    assert r["backfilled"]["follows_skipped"] == 1, f"没如实上报跳过: {r['backfilled']}"
    assert r["backfilled"]["follows"] == 0
    assert elapsed < 3.0, f"回填被跟随锁卡了 {elapsed:.2f}s(超时兜底没生效)"

    c = cs.get_conn(tmp_path)
    assert c.execute("SELECT COUNT(*) FROM follows").fetchone()[0] == 1

    assert mr._FOLLOW_LOCK.acquire(timeout=2), "回填把跟随锁泄漏了 —— 跟随写入将永久卡死"
    mr._FOLLOW_LOCK.release()


def test_backfill_skips_account_on_unreadable_file(tmp_path):
    """文件读不了时不能清空该账户已有影子数据(宁可旧, 不可错删)。"""
    from app.services import control_store as cs

    _write_account(tmp_path, "model_ok", [
        {"date": "2026-07-01", "side": "BUY", "code": "600000", "qty": 100,
         "price": 10.0, "amount": 1000.0, "fee": 5.0}])
    if cs.backfill_from_files(tmp_path).get("status") == "sqlite_unavailable":
        pytest.skip("sqlite 不可用")

    (tmp_path / "paper" / "model_ok.json").write_text("{坏json", encoding="utf-8")
    cs.backfill_from_files(tmp_path)
    c = cs.get_conn(tmp_path)
    n = c.execute("SELECT COUNT(*) FROM trades WHERE account_id=?", ("model_ok",)).fetchone()[0]
    assert n == 1, f"损坏文件把影子数据清掉了, 剩 {n} 条"
