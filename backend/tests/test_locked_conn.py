'DuckDB 加锁连接包装器回归(评审: 单连接非线程安全, 全仓35处直连绕过锁)'
from __future__ import annotations

import threading
from datetime import date

import duckdb

from app.datacore.repository import _LockedConn


def _seed(conn):
    conn.execute("CREATE TABLE t(a INTEGER, b DOUBLE, c VARCHAR, d DATE)")
    conn.execute("INSERT INTO t VALUES (1,1.5,'x',DATE '2026-07-15'),(2,NULL,'y',NULL)")


def test_fetchall_type_fidelity_vs_native():
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    raw = duckdb.connect(":memory:")
    _seed(w)
    _seed(raw)
    q = "SELECT * FROM t ORDER BY a"
    native = raw.execute(q).fetchall()
    wrapped = w.execute(q).fetchall()
    assert wrapped == native
    assert wrapped == [(1, 1.5, "x", date(2026, 7, 15)), (2, None, "y", None)]


def test_fetchone_and_params():
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    assert w.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    assert w.execute("SELECT a FROM t WHERE c = ?", ["x"]).fetchone() == (1,)


def test_empty_result_and_arrow():
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    assert w.execute("SELECT * FROM t WHERE a > 99").fetchall() == []
    assert w.execute("SELECT * FROM t WHERE a > 99").fetchone() is None
    assert w.execute("SELECT a FROM t").arrow().num_rows == 2


def test_ddl_does_not_raise():
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    w.execute("CREATE OR REPLACE VIEW v AS SELECT a FROM t")
    assert w.execute("SELECT COUNT(*) FROM v").fetchone() == (2,)


def test_concurrent_execute_is_safe():
    """并发 execute 不崩不错(单连接直连会崩/污染)。"""
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    errs: list = []
    barrier = threading.Barrier(24)

    def worker():
        barrier.wait()
        try:
            for _ in range(40):
                assert w.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
                assert len(w.execute("SELECT * FROM t").fetchall()) == 2
        except Exception as e:
            errs.append(repr(e))

    ts = [threading.Thread(target=worker) for _ in range(24)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, errs[:3]


def test_query_and_sql_materialize_under_lock():

    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    assert w.query("SELECT * FROM t ORDER BY a").fetchall() == [(1, 1.5, "x", date(2026, 7, 15)), (2, None, "y", None)]
    assert w.query("SELECT COUNT(*) FROM t").arrow().num_rows == 1
    assert w.sql("SELECT a FROM t WHERE a=1").fetchone() == (1,)


def test_mixed_query_execute_concurrent_safe():
    """混合 .query().arrow() 与 .execute() 并发不崩(原走 __getattr__ 会 closed pending result)。"""
    w = _LockedConn(duckdb.connect(":memory:"), threading.RLock())
    _seed(w)
    errs: list = []
    barrier = threading.Barrier(16)

    def worker(i):
        barrier.wait()
        try:
            for _ in range(60):
                if i % 2 == 0:
                    assert w.query("SELECT COUNT(*) FROM t").arrow().num_rows == 1
                else:
                    assert len(w.execute("SELECT * FROM t").fetchall()) == 2
        except Exception as e:
            errs.append(repr(e))

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, errs[:3]
