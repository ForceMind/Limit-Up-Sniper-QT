'批量永久删除已归档模型(模型页「删除已归档」一键清理)'
from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.services.quant_models import ModelStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/models", tags=["models"])


class PurgeArchivedIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post("/purge_archived")
def purge_archived(req: PurgeArchivedIn, request: Request) -> dict:
    store = ModelStore(request.app.state.repo.store.data_dir)
    deleted: list[dict] = []
    skipped: list[dict] = []
    for mid in dict.fromkeys(req.ids):
        m = store.get(mid)
        if m is None:
            skipped.append({"id": mid, "reason": "模型不存在(可能已被删除)"})
        elif m.status != "archived" or m.listed:
            skipped.append({"id": mid, "name": m.name,
                            "reason": f"当前不是「已归档且未上架」(状态 {m.status}, 上架={m.listed}), 未删除"})
        elif store.delete(mid):
            deleted.append({"id": mid, "name": m.name})
        else:
            skipped.append({"id": mid, "name": m.name, "reason": "删除失败"})
    logger.warning("批量永久删除已归档模型: 删除 %d 个, 跳过 %d 个; 已删: %s", len(deleted), len(skipped),
                   ",".join(d["id"] for d in deleted[:30]))
    return {"status": "ok", "deleted": len(deleted), "skipped": len(skipped),
            "deleted_models": deleted, "skipped_models": skipped}
