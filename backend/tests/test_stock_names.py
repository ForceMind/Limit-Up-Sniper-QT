"""#5 股票名解析: 持仓/交割的假名(新闻标题)在出口处强制用维表真名覆盖。"""
from __future__ import annotations

from app.services.stock_names import heal_names, resolve_stock_names


class _FakeDB:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, _sql, params=None):
        wanted = set(params or [])

        class _Res:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

        return _Res([(s, n) for s, n in self._rows if s in wanted])


class _FakeRepo:
    def execute_all(self, sql, params=None):
        return self.db.execute(sql, params).fetchall()

    def __init__(self, rows):
        self.db = _FakeDB(rows)


_REPO = _FakeRepo([("600487", "亨通光电"), ("000858", "五粮液"), ("600152", "维科技术")])


def test_resolve_names_by_code():
    out = resolve_stock_names(_REPO, ["600487", "000858", "999999"])
    assert out == {"600487": "亨通光电", "000858": "五粮液"}


def test_heal_overwrites_news_title_fake_names():
    rows = [
        {"code": "600152", "name": "中证转债指数开盘"},
        {"code": "000858", "name": "酒价内参7月10"},
        {"code": "600487", "name": ""},
        {"code": "999999", "name": "旧名保留"},
    ]
    heal_names(_REPO, rows)
    assert [r["name"] for r in rows] == ["维科技术", "五粮液", "亨通光电", "旧名保留"]


def test_heal_handles_suffix_codes_and_empty():
    rows = [{"code": "600487.SH", "name": "全光化或成明确演"}]
    heal_names(_REPO, rows)
    assert rows[0]["name"] == "亨通光电"
    heal_names(_REPO, [])
