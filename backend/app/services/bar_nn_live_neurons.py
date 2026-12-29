"""Serve stored model visualizations and dispatch optional activation export."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from app.services.bar_nn_server import scoring_preflight, snapshot_day_key
from app.services.nn_resolver import private_model_result
from app.services.safe_ids import DEFAULT_ID_RE


def export_network_neurons(data_dir, models: list, hhmm: str) -> dict:
    missing = scoring_preflight(data_dir, models)
    if missing:
        return {"status": "no_weights"} if missing["status"] == "no_models" else missing
    return private_model_result(
        "bar_nn_live_neurons", "export_network_neurons", data_dir, models, hhmm)


def export_live_neurons(data_dir, m, hhmm: str) -> dict:
    missing = scoring_preflight(data_dir, [m])
    if missing:
        return missing
    return private_model_result(
        "bar_nn_live_neurons", "export_live_neurons", data_dir, m, hhmm)


def _barnn_live_neurons_dir(data_dir) -> Path:
    p = Path(data_dir) / "barnn" / "live_neurons"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _agg_path(dd: Path, model_id: str, day8: str, hhmm: str) -> Path:
    return _barnn_live_neurons_dir(dd) / f"{model_id}_{day8}_{hhmm}.agg.json"


def _aggregate_frame(stocks: list, hhmm: str, sal_points: int = 60) -> dict:
    out: dict = {"time": hhmm, "n_stocks": len(stocks)}
    layers = {layer for stock in stocks for layer in (stock.get("node_act") or {})}
    for layer in sorted(layers):
        arrs = [s.get("node_act", {}).get(layer) for s in stocks]
        arrs = [a for a in arrs if a]
        if arrs:
            n = min(len(a) for a in arrs)
            m_ = np.mean(np.array([a[:n] for a in arrs], dtype=float), axis=0)
            out.setdefault("node_act", {})[layer] = np.round(m_, 4).tolist()
    sals = [s.get("saliency") for s in stocks]
    sals = [x for x in sals if x]
    if sals:
        n = min(len(x) for x in sals)
        mean_sal = np.mean(np.array([x[:n] for x in sals], dtype=float), axis=0)
        step = max(1, n // sal_points)
        out["saliency"] = np.round(mean_sal[::step], 4).tolist()
    scores = [s.get("score") for s in stocks if s.get("score") is not None]
    if scores:
        out["mean_score"] = round(float(np.mean(scores)), 4)
    return out


def live_neurons_timeline(data_dir, model_id: str, day: str) -> dict:
    d = _barnn_live_neurons_dir(data_dir)
    day8 = snapshot_day_key(day)
    times = list_live_neuron_times(data_dir, model_id, day)
    frames, graph = [], None
    for hhmm in times:
        ap = _agg_path(Path(data_dir), model_id, day8, hhmm)
        try:
            if ap.exists():
                frames.append(json.loads(ap.read_text(encoding="utf-8")))
            else:
                full = json.loads((d / f"{model_id}_{day8}_{hhmm}.json").read_text(encoding="utf-8"))
                frames.append(_aggregate_frame(full.get("stocks") or [], hhmm))
        except Exception:
            continue
    if times:
        try:
            last = json.loads((d / f"{model_id}_{day8}_{times[-1]}.json").read_text(encoding="utf-8"))
            graph = last.get("graph")
        except Exception:
            graph = None
    return {"status": "ok" if frames else "no_data", "day": day,
            "times": [f.get("time") for f in frames], "frames": frames, "graph": graph}


def list_live_neuron_times(data_dir, model_id: str, day: str) -> list[str]:
    day8 = snapshot_day_key(day)
    if not DEFAULT_ID_RE.fullmatch(model_id) or not day8:
        return []
    prefix = f"{model_id}_{day8}_"
    out = []
    for f in sorted(_barnn_live_neurons_dir(data_dir).glob(f"{prefix}*.json")):
        hhmm = f.stem[len(prefix):]
        if len(hhmm) == 4 and hhmm.isdigit():
            out.append(hhmm)
    return sorted(out)


def load_live_neurons(data_dir, model_id: str, day: str, hhmm: str = "") -> dict:
    times = list_live_neuron_times(data_dir, model_id, day)
    if not times:
        return {"status": "no_data"}
    if hhmm:
        if hhmm not in times:
            return {"status": "no_data", "time": hhmm}
    else:
        hhmm = times[-1]
    f = _barnn_live_neurons_dir(data_dir) / f"{model_id}_{snapshot_day_key(day)}_{hhmm}.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {"status": "no_data", "time": hhmm}
    return {"status": "ok", "day": day, **data}
