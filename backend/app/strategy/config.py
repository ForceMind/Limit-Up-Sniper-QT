'策略配置持久化 — 读写用户覆盖值'
from __future__ import annotations

import json
import logging
from pathlib import Path

from app.services.safe_ids import UnsafeEntityId, safe_entity_file

logger = logging.getLogger(__name__)


def _overrides_dir(data_dir: Path) -> Path:
    d = data_dir / "user_data" / "strategy_overrides"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(data_dir: Path, strategy_id: str) -> Path:
    'strategy_id → override 文件路径'
    return safe_entity_file(_overrides_dir(data_dir), strategy_id, entity_name="strategy_id")


def load_override(data_dir: Path, strategy_id: str) -> dict:
    """读取策略的用户覆盖配置，不存在返回空 dict"""
    # 非法 strategy_id 按"无覆盖配置"处理(读路径, 不是静默回退——非法 id 本来就不
    # 可能对应真实覆盖文件), 同时挡住穿越读任意 json 文件。打日志留痕。
    try:
        p = _path(data_dir, strategy_id)
    except UnsafeEntityId as e:
        logger.warning("拒绝按非法 strategy_id 读取 override: %s", e)
        return {}
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        # 清理 basic_filter 中值为 None/空的键（避免固化无意义的空值）
        bf = data.get("basic_filter")
        if isinstance(bf, dict):
            cleaned = {k: v for k, v in bf.items() if v is not None}
            if cleaned:
                data["basic_filter"] = cleaned
            else:
                del data["basic_filter"]
        return data
    except Exception as e:
        logger.warning("load override %s failed: %s", strategy_id, e)
        return {}


def save_override(data_dir: Path, strategy_id: str, overrides: dict) -> None:
    """保存策略的用户覆盖配置（全量覆盖写）"""
    p = _path(data_dir, strategy_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")


def delete_override(data_dir: Path, strategy_id: str) -> None:
    """删除策略的用户覆盖配置（重置为默认值）"""


    try:
        p = _path(data_dir, strategy_id)
    except UnsafeEntityId as e:
        logger.warning("拒绝按非法 strategy_id 删除 override: %s", e)
        return
    if p.exists():
        p.unlink()


def list_overrides(data_dir: Path) -> dict[str, dict]:
    """返回所有策略的覆盖配置 {strategy_id: overrides}"""
    d = _overrides_dir(data_dir)
    result: dict[str, dict] = {}
    for f in d.glob("*.json"):
        try:
            sid = f.stem
            result[sid] = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
    return result
