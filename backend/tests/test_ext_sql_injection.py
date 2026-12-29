from __future__ import annotations

import duckdb
import pytest

from app.services.ext_sql import parse_ext_columns, quote_ident, safe_ext_select_sql


@pytest.mark.parametrize("malicious", [
    "evil;drop table x.field",
    "evil--comment.field",
    'evil".field',
    "../../etc/passwd.field",
    "a b.field",
])
def test_parse_ext_columns_drops_malicious_config_id(malicious):
    assert parse_ext_columns(malicious) == []


def test_parse_ext_columns_keeps_legit_pairs():
    assert parse_ext_columns("industry_rating.score,fund_flow.net_inflow") == [
        ("industry_rating", "score"), ("fund_flow", "net_inflow"),
    ]


def test_parse_ext_columns_allows_non_ascii_field_name():
    """field_name 来自用户上传 CSV 的列名, 允许中文——不能按字符集拒绝合法列名。"""
    assert parse_ext_columns("concept.所属概念") == [("concept", "所属概念")]


def test_parse_ext_columns_drops_null_byte_field_name():
    assert parse_ext_columns("concept.evil\x00field") == []


def test_parse_ext_columns_mixed_batch_keeps_only_legit():
    """一次请求里混了合法与恶意分量——只丢恶意的那部分, 不因为一条脏就全砍。"""
    got = parse_ext_columns("industry_rating.score,evil;drop.x,fund_flow.net_inflow")
    assert got == [("industry_rating", "score"), ("fund_flow", "net_inflow")]


def test_quote_ident_escapes_embedded_quote():
    assert quote_ident('a"b') == '"a""b"'


@pytest.mark.parametrize("bad_config_id", [
    "evil; DROP TABLE canary; --",
    "../../etc/passwd",
    "a b",
    "",
])
def test_safe_ext_select_sql_rejects_bad_config_id(bad_config_id):
    with pytest.raises(ValueError):
        safe_ext_select_sql(bad_config_id, "score")


def test_safe_ext_select_sql_rejects_null_byte_field_name():
    with pytest.raises(ValueError):
        safe_ext_select_sql("cfg", "evil\x00field")


def test_safe_ext_select_sql_shape():
    assert safe_ext_select_sql("cfg", "score") == 'SELECT symbol, "score" FROM ext_cfg'
    assert safe_ext_select_sql("cfg", 'a"b') == 'SELECT symbol, "a""b" FROM ext_cfg'


@pytest.fixture
def db():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE canary(x INTEGER)")
    con.execute("INSERT INTO canary VALUES (1)")
    con.execute('CREATE TABLE ext_legit_cfg(symbol VARCHAR, score DOUBLE)')
    con.execute("INSERT INTO ext_legit_cfg VALUES ('600000.SH', 88.5)")
    yield con
    con.close()


def test_malicious_field_name_does_not_execute_extra_statement(db):
    """field_name 里塞一个双引号 + 分号 + DROP——转义后 DuckDB 应该只报"列不存在"
    (或类似语法错误), canary 表必须原封不动。"""
    malicious_field = 'score"; DROP TABLE canary; --'
    sql = safe_ext_select_sql("legit_cfg", malicious_field)

    with pytest.raises(duckdb.Error):
        db.execute(sql)


    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)]


def test_malicious_field_name_that_actually_drops_when_unescaped(db):

    malicious_field = (
        'score" FROM ext_legit_cfg; DROP TABLE canary; SELECT symbol, "score'
    )
    sql = safe_ext_select_sql("legit_cfg", malicious_field)

    with pytest.raises(duckdb.Error):
        db.execute(sql)

    assert db.execute("SELECT x FROM canary").fetchall() == [(1,)], (
        "canary 表被删了——转义失效, 多语句注入真的执行了")


def test_malicious_config_id_never_reaches_sql_via_parse_then_select():
    """真实调用形状: 先过 parse_ext_columns 白名单, 再拼 SQL——恶意 config_id
    在第一关就被丢弃, 根本不会走到 safe_ext_select_sql。"""
    specs = parse_ext_columns("evil; DROP TABLE canary; --.score")
    assert specs == [], "恶意 config_id 不该活过 parse_ext_columns"


def test_legit_query_still_works(db):
    sql = safe_ext_select_sql("legit_cfg", "score")
    rows = db.execute(sql).fetchall()
    assert rows == [("600000.SH", 88.5)]
