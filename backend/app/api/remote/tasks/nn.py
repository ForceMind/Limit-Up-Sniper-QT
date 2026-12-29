'nn 批次(P4-1 增量 B 第一批): 9 个只读查询, 原样搬自 `_run_task_body`'
from __future__ import annotations

import logging

from fastapi import HTTPException

from app.api.remote.common import _attach_names_remote, _require_network_remote
from app.api.remote.tasks import Ctx, register

logger = logging.getLogger(__name__)


@register("nn_daily_scores_dates")
def nn_daily_scores_dates(c: Ctx) -> dict:


    from app.services.bar_nn_server import list_daily_score_dates
    mid = str(c.q("model_id", "") or "").strip()
    if not mid or not c.store.get(mid):
        raise HTTPException(status_code=404, detail="模型不存在")
    return {"task": c.task, "model_id": mid, "dates": list_daily_score_dates(c.dd, mid)}


@register("nn_daily_scores")
def nn_daily_scores(c: Ctx) -> dict:
    # 全市场打分明细(单日): 支持股票代码/名称模糊筛选 + 分页(列表页硬标准: 表头由
    # 前端渲染/筛选=q/分页=limit+offset)。date 缺省取该模型最新一份。
    from app.services.bar_nn_server import load_daily_scores
    mid = str(c.q("model_id", "") or "").strip()
    if not mid or not c.store.get(mid):
        raise HTTPException(status_code=404, detail="模型不存在")

    def _cap2(name, default, lo, hi):
        try:
            return max(lo, min(hi, int(c.q(name, default))))
        except (TypeError, ValueError):
            return default
    day = str(c.q("date", "") or "").strip()
    res = load_daily_scores(c.dd, mid, day)
    if res["status"] != "ok":
        return {"task": c.task, "model_id": mid, **res}
    df = res["df"]
    q = str(c.q("q", "") or "").strip().lower()
    if q:
        df = df.filter(df["symbol"].str.to_lowercase().str.contains(q, literal=True))
    total = df.height
    limit = _cap2("limit", 100, 1, 2000)
    offset = max(0, _cap2("offset", 0, 0, 10 ** 9))
    page = df.sort("rank").slice(offset, limit)
    return {"task": c.task, "model_id": mid, "day": res["day"], "total": total,
            "items": page.to_dicts()}


@register("nn_live_scores_times")
def nn_live_scores_times(c: Ctx) -> dict:


    from app.services.bar_nn_server import list_live_score_times
    mid = _require_network_remote(c.q("network_id", ""))
    from datetime import date as _date3
    day = str(c.q("date", "") or "").strip() or _date3.today().isoformat()
    return {"task": c.task, "network_id": mid, "day": day,
            "times": list_live_score_times(c.dd, mid, day)}


@register("nn_live_scores")
def nn_live_scores(c: Ctx) -> dict:
    # 实时打分明细(某日某时间点, 缺省=当日最新一份)。与 nn_daily_scores 同一套
    # 分页/搜索契约, 差别只是多了个 time 参数选具体快照。
    from app.services.bar_nn_server import load_live_scores
    mid = _require_network_remote(c.q("network_id", ""))

    def _cap4(name, default, lo, hi):
        try:
            return max(lo, min(hi, int(c.q(name, default))))
        except (TypeError, ValueError):
            return default
    from datetime import date as _date4
    day = str(c.q("date", "") or "").strip() or _date4.today().isoformat()
    hhmm = str(c.q("time", "") or "").strip()
    res = load_live_scores(c.dd, mid, day, hhmm)
    if res["status"] != "ok":
        return {"task": c.task, "network_id": mid, **res}
    df = res["df"]
    q = str(c.q("q", "") or "").strip().lower()
    if q:
        df = df.filter(df["symbol"].str.to_lowercase().str.contains(q, literal=True))
    total = df.height
    limit = _cap4("limit", 100, 1, 2000)
    offset = max(0, _cap4("offset", 0, 0, 10 ** 9))
    page = df.sort("rank").slice(offset, limit)
    return {"task": c.task, "network_id": mid, "day": res["day"], "time": res["time"],
            "total": total, "items": page.to_dicts()}


@register("nn_networks")
def nn_networks(c: Ctx) -> dict:
    from app.services.bar_nn_server import list_nn_networks
    return {"task": c.task, "networks": list_nn_networks(c.dd, c.store)}


@register("list_scoring_networks")
def list_scoring_networks(c: Ctx) -> dict:

    from app.services import scoring_networks
    scoring_networks.ensure_seeded(c.dd, c.store)
    return {"task": c.task, "networks": [n.to_json() for n in
                                          scoring_networks.list_scoring_networks(c.dd)]}


@register("set_scoring_network_enabled")
def set_scoring_network_enabled(c: Ctx) -> dict:

    from app.services import scoring_networks
    network_id = str(c.q("network_id", "")).strip()
    if not network_id:
        raise HTTPException(status_code=400, detail="缺少 network_id")
    entry = scoring_networks.find_by_network_id(c.dd, network_id)
    if entry is None:
        raise HTTPException(status_code=404,
                            detail=f"网络 {network_id!r} 未登记(先跑 list_scoring_networks"
                                   f"或 nn_networks 触发自动登记)")
    updated = scoring_networks.update(c.dd, entry.digest, enabled=bool(c.q("enabled", True)))
    return {"task": c.task, **updated.to_json()}


@register("set_scoring_network_label")
def set_scoring_network_label(c: Ctx) -> dict:
    """改某个网络的展示名称/说明(i按钮展示的那段文字)——同样与模型状态无关。"""
    from app.services import scoring_networks
    network_id = str(c.q("network_id", "")).strip()
    if not network_id:
        raise HTTPException(status_code=400, detail="缺少 network_id")
    entry = scoring_networks.find_by_network_id(c.dd, network_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"网络 {network_id!r} 未登记")
    label = c.q("label", None)
    note = c.q("note", None)
    updated = scoring_networks.update(
        c.dd, entry.digest,
        label=(str(label) if label is not None else None),
        note=(str(note) if note is not None else None))
    return {"task": c.task, **updated.to_json()}


@register("nn_live_scores_timeline")
@register("nn_live_neurons_timeline")
def nn_timelines(c: Ctx) -> dict:


    from datetime import date as _date7
    mid = _require_network_remote(c.q("network_id", ""))
    day = str(c.q("date", "") or "").strip() or _date7.today().isoformat()
    if c.task == "nn_live_scores_timeline":
        from app.services.bar_nn_server import live_scores_timeline
        try:
            top_n = max(1, min(50, int(c.q("top_n", 20))))
        except (TypeError, ValueError):
            top_n = 20
        out = live_scores_timeline(c.dd, mid, day, top_n=top_n)
        for fr in out.get("frames", []):
            _attach_names_remote(c.request, fr.get("top") or [])
    else:
        from app.services.bar_nn_live_neurons import live_neurons_timeline
        out = live_neurons_timeline(c.dd, mid, day)
    return {"task": c.task, "network_id": mid, **out}


@register("nn_live_neurons_times")
def nn_live_neurons_times(c: Ctx) -> dict:


    from app.services.bar_nn_live_neurons import list_live_neuron_times
    mid = _require_network_remote(c.q("network_id", ""))
    from datetime import date as _date5
    day = str(c.q("date", "") or "").strip() or _date5.today().isoformat()
    return {"task": c.task, "network_id": mid, "day": day,
            "times": list_live_neuron_times(c.dd, mid, day)}


@register("nn_live_neurons")
def nn_live_neurons(c: Ctx) -> dict:
    # 实时神经元透视明细(某日某时间点, 缺省=今天最新一份)。
    from app.services.bar_nn_live_neurons import load_live_neurons
    mid = _require_network_remote(c.q("network_id", ""))
    from datetime import date as _date6
    day = str(c.q("date", "") or "").strip() or _date6.today().isoformat()
    hhmm = str(c.q("time", "") or "").strip()
    return {"task": c.task, "network_id": mid, **load_live_neurons(c.dd, mid, day, hhmm)}


@register("backfill_barnn_history")
def backfill_barnn_history(c: Ctx) -> dict:


    from app.config import settings as _cfg
    from app.data_providers.registry import get_provider
    from app.services.bar_nn_live import backfill_history_bars
    prov = get_provider(getattr(_cfg, "data_provider", "biying"))
    try:
        need = int(c.q("need", 5))
    except (TypeError, ValueError):
        need = 5
    return {"task": c.task,
            **backfill_history_bars(c.request.app.state.repo, prov, c.dd, need=need)}


@register("get_barnn_state")
def get_barnn_state(c: Ctx) -> dict:

    import json as _json

    from app.services.bar_nn_server import _barnn_dir
    p = _barnn_dir(c.dd) / "ema_state.json"
    if not p.exists():
        return {"task": c.task, "status": "not_found"}
    try:
        st = _json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"state读取失败: {str(e)[:80]}") from e
    return {"task": c.task, "status": "ok", "last_day": st.get("last_day", ""),
            "holds": st.get("holds") or ({} if not st.get("hold")
                                         else {"legacy": st.get("hold")})}


@register("set_barnn_state")
def set_barnn_state(c: Ctx) -> dict:


    import json as _json

    from app.services.bar_nn_server import _barnn_dir, save_ema_state
    incoming = dict(c.body.get("state") or {})
    try:
        cur_p = _barnn_dir(c.dd) / "ema_state.json"
        cur = _json.loads(cur_p.read_text(encoding="utf-8")) if cur_p.exists() else {}
        merged_holds = dict(cur.get("holds") or {})
        if incoming.get("holds"):
            merged_holds.update(incoming["holds"])
        elif incoming.get("hold"):
            from app.services.quant_models import (
                ModelStore,
                is_external_rebalance_model,
                is_model_trading,
            )
            nn = [m for m in ModelStore(c.dd).list()
                  if is_model_trading(m) and is_external_rebalance_model(m)]
            if nn:
                merged_holds[nn[0].id] = dict(incoming["hold"])
        state = {"ema": incoming.get("ema") or cur.get("ema") or {},
                 "holds": merged_holds,
                 "last_day": incoming.get("last_day") or cur.get("last_day", "")}
        res = save_ema_state(c.dd, state)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    logger.info("set_barnn_state 完成(合并): %s", res)
    return {"task": c.task, "status": "ok", **res}


@register("barnn_archive_repair")
def barnn_archive_repair(c: Ctx) -> dict:


    from pathlib import Path

    from app.services.bar_nn_archive import quarantine_anomalous
    bdir = Path(c.dd) / "barnn"
    confirm = str(c.q("confirm", "")).lower() in ("1", "true", "yes")
    return {"task": c.task, "confirm": confirm, **quarantine_anomalous(bdir, confirm=confirm)}
