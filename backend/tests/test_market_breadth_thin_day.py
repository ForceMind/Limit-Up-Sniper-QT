'市场宽度剔除盘中薄数据日回归测试'
from __future__ import annotations


class _FakeDB:
    def execute(self, q):
        class _R:
            def fetchall(self):

                return [
                    ("2026-07-08", 4, 2, 2, 0, 0, -0.013, -0.006),
                    ("2026-07-07", 5000, 2600, 2300, 50, 20, 0.002, 0.001),
                    ("2026-07-04", 4980, 2400, 2500, 40, 30, -0.001, -0.002),
                ]
        return _R()


class _FakeRepo:
    db = _FakeDB()

    def execute_all(self, sql, params=None):
        return self.db.execute(sql).fetchall()


def test_market_breadth_drops_thin_intraday_day():
    from app.services import market_breadth as mb
    mb._cache.update(data=None, ts=0)
    out = mb.market_breadth(_FakeRepo(), days=10)
    dates = [d["date"] for d in out]
    assert "2026-07-08" not in dates, "薄数据日(total=4)应被剔除"
    assert "2026-07-07" in dates and "2026-07-04" in dates, "完整交易日应保留"
    mb._cache.update(data=None, ts=0)
