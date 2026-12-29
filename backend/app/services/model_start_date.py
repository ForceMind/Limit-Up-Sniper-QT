from __future__ import annotations

import logging
import re
from datetime import date

logger = logging.getLogger(__name__)

# lineage 里标记"这是复制出来的副本"的键。**故意不用 parent_id**: parent_id 是进化/
# 权重派生的谱系键(data.py 派生新权重模型时写它), 副本不是子代, 不能冒充。
DUPLICATED_FROM_KEY = "duplicated_from"


_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def cn_today() -> date:
    """北京时间的今天。走 trade_calendar 模块属性(而非 from-import), 测试可注入 cn_now。"""
    from app.services import trade_calendar
    return trade_calendar.cn_now().date()


def parse_start_date(value) -> date | None:
    """空 → None; 合法 `YYYY-MM-DD` → date; 其它一律 ValueError(中文)。"""
    s = "" if value is None else value
    if not isinstance(s, str):
        raise ValueError(f"开始交易日必须是 YYYY-MM-DD 格式的字符串, 收到 {value!r}")
    s = s.strip()
    if not s:
        return None
    if not _ISO_DATE_RE.fullmatch(s):
        raise ValueError(f"开始交易日必须是 YYYY-MM-DD 格式, 收到 {value!r}")
    try:
        return date.fromisoformat(s)
    except ValueError as e:
        raise ValueError(f"开始交易日不是有效日期: {value!r}") from e


def is_pending_start(m, today: date | None = None) -> bool:
    """模型是否**还没到开始交易日**(True = 今天不许交易)。空 start_date → False。"""
    raw = getattr(m, "start_date", "") or ""
    try:
        sd = parse_start_date(raw)
    except ValueError as e:
        logger.warning("模型 %s 的开始交易日非法, 按待开始处理(不交易): %s",
                       getattr(m, "id", "?"), e)
        return True
    if sd is None:
        return False
    return (today or cn_today()) < sd


def is_duplicate_model(m) -> bool:
    """是否为复制出来的副本(lineage.duplicated_from 非空)。"""
    return bool((getattr(m, "lineage", None) or {}).get(DUPLICATED_FROM_KEY))


def assert_start_date_sane(value) -> None:
    """save() 落盘前的格式校验: 非空必须是合法 `YYYY-MM-DD`。"""
    parse_start_date(value)


def assert_start_date_change_allowed(old: dict | None, new: dict,
                                     today: date | None = None) -> None:
    'save() 落盘前的不可变校验: 已起跑的模型不许再改开始交易日'
    if not isinstance(old, dict):
        return
    old_sd = str(old.get("start_date") or "").strip()
    new_sd = str(new.get("start_date") or "").strip()
    if old_sd == new_sd:
        return
    if old_sd:
        try:
            od = parse_start_date(old_sd)
        except ValueError:
            return
        if od is not None and od <= (today or cn_today()):
            raise ValueError(f"模型已于 {old_sd} 起跑, 开始交易日不可再改"
                             f"(试图改为 {new_sd or '空'})")
        return
    if old.get("listed") or old.get("status") == "running":
        raise ValueError(f"模型已在交易中(未设开始交易日即立即交易), 不可再补设开始交易日"
                         f"(试图设为 {new_sd})")
