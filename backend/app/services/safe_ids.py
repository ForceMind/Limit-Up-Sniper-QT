'动态 id → 文件系统路径的统一安全校验'
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

# 默认 id 白名单: 字母/数字/下划线/连字符, 1~80 位 —— 是本仓已有的 ModelStore._MODEL_ID_RE
# / nn_registry._ID_RE 的并集(两者格式实际相同)。各 store 需要更窄的字符集(如策略 id
# 历来只收小写)时可传入更窄的 id_re —— 只能收窄, 传更宽的正则等于绕过本函数的意义。
DEFAULT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class UnsafeEntityId(ValueError):
    'entity_id 未通过格式校验或越界校验'


def _check_format(entity_id: str, id_re: re.Pattern[str], entity_name: str) -> None:
    if not isinstance(entity_id, str) or not id_re.fullmatch(entity_id):
        raise UnsafeEntityId(
            f"非法{entity_name}(只允许字母/数字/下划线/连字符, 需匹配 {id_re.pattern}): "
            f"{entity_id!r}"
        )


def _check_contained(candidate: Path, base_dir: Path, entity_id: str, entity_name: str) -> Path:
    base_resolved = base_dir.resolve()
    cand_resolved = candidate.resolve()
    if not cand_resolved.is_relative_to(base_resolved):
        raise UnsafeEntityId(f"{entity_name}解析后落在目录之外: {entity_id!r}")
    return candidate


def safe_entity_file(
    base_dir: Path,
    entity_id: str,
    *,
    suffix: str = ".json",
    id_re: re.Pattern[str] = DEFAULT_ID_RE,
    entity_name: str = "id",
) -> Path:
    '`base_dir/{entity_id}{suffix}`'
    _check_format(entity_id, id_re, entity_name)
    return _check_contained(base_dir / f"{entity_id}{suffix}", base_dir, entity_id, entity_name)


def safe_entity_dir(
    base_dir: Path,
    entity_id: str,
    *,
    id_re: re.Pattern[str] = DEFAULT_ID_RE,
    entity_name: str = "id",
) -> Path:
    """`base_dir/{entity_id}/` —— 一个 id 对应一个子目录的 store 用这个
    (如 ExtConfigStore: data/ext_data/{config_id}/config.json)。"""
    _check_format(entity_id, id_re, entity_name)
    return _check_contained(base_dir / entity_id, base_dir, entity_id, entity_name)


def safe_entity_path(
    base_dir: Path,
    entity_id: str,
    build: Callable[[str], str],
    *,
    id_re: re.Pattern[str] = DEFAULT_ID_RE,
    entity_name: str = "id",
) -> Path:
    '`base_dir / build(entity_id)`'
    _check_format(entity_id, id_re, entity_name)
    return _check_contained(base_dir / build(entity_id), base_dir, entity_id, entity_name)
