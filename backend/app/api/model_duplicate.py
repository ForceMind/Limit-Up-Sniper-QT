"""管理端复制接口：单日保留原响应，多日共用远程任务的整批校验与回滚。"""
from fastapi import HTTPException

from app.services.model_duplicate import DuplicateError, duplicate_many, duplicate_model
from app.services.quant_models import ModelStore, QuantModel


def _summary(m: QuantModel, source: str) -> dict:
    return {"id": m.id, "name": m.name, "start_date": m.start_date, "status": m.status,
            "duplicated_from": source}


def duplicate_response(store: ModelStore, model_id: str, payload: dict) -> dict:
    name = payload.get("name")
    try:
        if "start_dates" in payload:
            if "start_date" in payload:
                raise HTTPException(400, "单日和多日参数不能同时传入")
            copies = duplicate_many(store, model_id, payload["start_dates"], name_prefix=name)
            return {"created": len(copies), "copies": [_summary(m, model_id) for m in copies]}
        return _summary(duplicate_model(store, model_id, start_date=payload.get("start_date"),
                                        name=name), model_id)
    except DuplicateError as e:
        raise HTTPException(status_code=e.http_status, detail=e.detail()) from None
