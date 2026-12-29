from __future__ import annotations

import copy
import logging
from datetime import date

from app.services.model_start_date import DUPLICATED_FROM_KEY, cn_today, parse_start_date
from app.services.quant_models import (
    _SAVE_LOCK,
    ModelStore,
    QuantModel,
    listable_error,
    new_model_id,
)

logger = logging.getLogger(__name__)

_NAME_MAX = 80


class DuplicateError(ValueError):
    """复制被拒。http_status 供 API 层直接转 HTTP 状态码。"""
    http_status = 400
    existing_id = ""

    def detail(self):
        return str(self)


class DuplicateNotFound(DuplicateError):
    http_status = 404


class DuplicateInvalid(DuplicateError):
    http_status = 400


class DuplicateConflict(DuplicateError):
    http_status = 409

    def __init__(self, msg: str, existing_id: str = ""):
        super().__init__(msg)
        self.existing_id = existing_id

    def detail(self):
        if self.existing_id:
            return {"reason": str(self), "existing_id": self.existing_id}
        return str(self)


def _check_start_date(raw, *, data_dir, today: date) -> date:
    from app.services.trade_calendar import is_trading_day
    try:
        d = parse_start_date(raw)
    except ValueError as e:
        raise DuplicateInvalid(str(e)) from None
    if d is None:
        raise DuplicateInvalid("必须指定开始交易日(YYYY-MM-DD)")
    if d <= today:
        raise DuplicateInvalid(f"开始交易日必须严格晚于今天({today.isoformat()}), 收到 {raw}")
    if not is_trading_day(d, data_dir=data_dir):
        raise DuplicateInvalid(f"开始交易日 {raw} 不是交易日(周末或法定休市)")
    return d


def _check_name(name) -> str:
    if name is None:
        return ""
    if not isinstance(name, str):
        raise DuplicateInvalid(f"名称必须是字符串, 收到 {type(name).__name__}")
    name = name.strip()
    if len(name) > _NAME_MAX:
        raise DuplicateInvalid(f"名称过长(最多 {_NAME_MAX} 字)")
    return name


def _plan(store: ModelStore, model_id: str, start_dates, today: date):
    """全部校验, 不落盘。返回 (原模型, [开始交易日 date, ...])。"""
    src = store.get(model_id)
    if src is None:
        raise DuplicateNotFound(f"原模型不存在: {model_id}")
    # 副本直接落在交易态(running), 与其它置交易态入口同一真源闸
    err = listable_error(src)
    if err:
        raise DuplicateInvalid(f"原模型不可进入交易态, 不能复制: {err}")
    if not isinstance(start_dates, list) or not start_dates:
        raise DuplicateInvalid("开始交易日列表不能为空")
    data_dir = store.dir.parent
    days = [_check_start_date(raw, data_dir=data_dir, today=today) for raw in start_dates]
    if len(set(days)) != len(days):
        raise DuplicateInvalid("开始交易日列表里有重复日期")
    existing = {m.start_date: m.id for m in store.list()
                if (m.lineage or {}).get(DUPLICATED_FROM_KEY) == src.id}
    for d in days:
        if d.isoformat() in existing:
            raise DuplicateConflict(
                f"原模型 {src.id} 已有起跑日 {d.isoformat()} 的副本 {existing[d.isoformat()]}, "
                "不重复创建", existing_id=existing[d.isoformat()])
    return src, days


def _build(src: QuantModel, new_id: str, d: date, name: str) -> QuantModel:
    sd = d.isoformat()
    kid = QuantModel(
        id=new_id,
        name=name,
        source=src.source,
        genome=copy.deepcopy(src.genome),
        metrics=copy.deepcopy(src.metrics),
        window=copy.deepcopy(src.window),
        initial_capital=src.initial_capital,
        trial_started_at=sd,
        start_date=sd,
        note=f"复制自 {src.id} {src.name}, 起跑日 {sd}",
        lineage={**copy.deepcopy(src.lineage or {}), DUPLICATED_FROM_KEY: src.id},
        backtest_curve=copy.deepcopy(src.backtest_curve),
        artifact_digests=dict(src.artifact_digests or {}),
    )
    # 置交易态: 已在 _plan 过 listable_error; 到 start_date 前 is_model_trading 为假
    kid.status = "running"
    kid.listed = False
    kid.bound_to_paper = False
    return kid


def duplicate_many(store: ModelStore, model_id: str, start_dates, *,
                   name_prefix=None, today: date | None = None) -> list[QuantModel]:
    """按多个开始交易日复制。**先全部校验, 全部通过才逐个创建**; 名称 = 前缀·MMDD起跑。"""
    return _create(store, model_id, start_dates, prefix=_check_name(name_prefix),
                   full_name="", today=today or cn_today())


def duplicate_model(store: ModelStore, model_id: str, *, start_date, name=None,
                    today: date | None = None) -> QuantModel:
    """单个复制。name 缺省为 "<原name>·<MMDD>起跑"。"""
    return _create(store, model_id, [start_date], prefix="", full_name=_check_name(name),
                   today=today or cn_today())[0]


def _create(store: ModelStore, model_id: str, start_dates, *, prefix: str,
            full_name: str, today: date) -> list[QuantModel]:
    created: list[QuantModel] = []
    # 持全类落盘锁: "新 id 不存在 / 同日副本不存在"的检查与落盘之间不留窗口
    # (凭空构造的对象走 save 的全量替换旁路, 不做 CAS, 只能靠这里先确认不存在)。
    with _SAVE_LOCK:
        src, days = _plan(store, model_id, start_dates, today)
        ids: list[str] = []
        for _ in days:
            nid = new_model_id()
            if nid == src.id or nid in ids or store.get(nid) is not None:
                raise DuplicateConflict(f"新模型 id 已存在: {nid}, 请重试")
            ids.append(nid)
        kids = [_build(src, nid, d,
                       full_name or f"{prefix or src.name}·{d.strftime('%m%d')}起跑")
                for nid, d in zip(ids, days, strict=True)]
        try:
            for kid in kids:
                store.save(kid)
                created.append(kid)
        except Exception:
            # 落盘中途失败(磁盘/校验): 回滚本次已建的副本, 不留半成品
            for kid in created:
                store.delete(kid.id)
            raise
    logger.warning("模型 %s 复制出 %d 个副本: %s", src.id, len(created),
                   ", ".join(f"{k.id}@{k.start_date}" for k in created))
    return created
