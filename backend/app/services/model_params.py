"""Validate and update model rank parameters."""
from __future__ import annotations

import logging

from app.services.quant_models import ModelStore

logger = logging.getLogger(__name__)

ALLOWED_FIELDS = frozenset({"in_rank", "out_rank"})
MAX_RANK = 500


class ParamUpdateError(ValueError):
    pass


def update_model_params(store: ModelStore, model_id: str, patch: dict) -> dict:
    model = store.get(model_id)
    if model is None:
        raise LookupError(f"模型不存在: {model_id}")

    bad = set(patch) - ALLOWED_FIELDS
    if bad:
        raise ParamUpdateError(
            f"不允许修改的参数: {sorted(bad)}(白名单: {sorted(ALLOWED_FIELDS)})")
    if not patch:
        raise ParamUpdateError("未指定要修改的参数")

    params = dict(model.genome.params or {})
    before = {k: params.get(k) for k in patch}
    try:
        params.update({k: int(v) for k, v in patch.items()})
    except (TypeError, ValueError, OverflowError) as e:
        raise ParamUpdateError("参数必须是整数") from e

    in_rank, out_rank = params.get("in_rank"), params.get("out_rank")
    if in_rank is None or out_rank is None:
        from app.services.nn_resolver import (
            PrivateModelUnavailable, default_ranks, private_models_enabled,
        )
        if not private_models_enabled():
            raise ParamUpdateError("需明确设置 in_rank 和 out_rank")
        try:
            default_in, default_out = default_ranks()
        except PrivateModelUnavailable as exc:
            raise ParamUpdateError(str(exc)) from exc
        in_rank = default_in if in_rank is None else in_rank
        out_rank = default_out if out_rank is None else out_rank
    try:
        in_rank, out_rank = int(in_rank), int(out_rank)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ParamUpdateError("参数必须是整数") from exc
    if not 1 <= in_rank < out_rank <= MAX_RANK:
        raise ParamUpdateError(
            f"缓冲带非法: 需满足 1<=in_rank({in_rank})<out_rank({out_rank})<={MAX_RANK}")

    model.genome.params = params
    store.save(model)
    after = {k: params.get(k) for k in patch}

    logger.info("模型组合参数已更新: %s(%s) %s → %s", model.name, model_id, before, after)
    return {"name": model.name, "before": before, "after": after}
