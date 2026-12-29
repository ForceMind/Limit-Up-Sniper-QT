'ext_columns 动态列 → DuckDB SQL 的唯一安全出口'
from __future__ import annotations

import re

_CONFIG_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def quote_ident(name: str) -> str:
    """SQL 标识符安全转义: 双引号包裹, 内部双引号加倍(防止跳出标识符上下文)。"""
    return '"' + name.replace('"', '""') + '"'


def parse_ext_columns(ext_columns: str | None) -> list[tuple[str, str]]:
    "`'config_id1.field1,config_id2.field2'` → `[(config_id, field_name), ...]`"
    if not ext_columns:
        return []
    result: list[tuple[str, str]] = []
    for part in ext_columns.split(","):
        part = part.strip()
        if "." not in part:
            continue
        config_id, field_name = part.split(".", 1)
        config_id = config_id.strip()
        field_name = field_name.strip()
        if not config_id or not field_name:
            continue
        if not _CONFIG_ID_RE.match(config_id):
            continue
        if "\x00" in field_name:
            continue
        result.append((config_id, field_name))
    return result


def safe_ext_select_sql(config_id: str, field_name: str) -> str:
    '构造 `SELECT symbol, "field" FROM ext_{config_id}`'
    if not _CONFIG_ID_RE.match(config_id):
        raise ValueError(f"非法 config_id(只允许字母/数字/下划线, 1~64 位): {config_id!r}")
    if "\x00" in field_name:
        raise ValueError("field_name 含非法空字节")
    return f"SELECT symbol, {quote_ident(field_name)} FROM ext_{config_id}"
