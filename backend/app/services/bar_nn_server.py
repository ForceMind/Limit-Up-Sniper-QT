"""Read and publish scoring artifacts and dispatch private model operations."""
from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime
from pathlib import Path

from app.services import nn_resolver
from app.services.safe_ids import DEFAULT_ID_RE

logger = logging.getLogger(__name__)
LIVE_KEEP_DAYS = 60
_FRAME_TOP_MAX = 50
EMA_SCORE_ABS_MAX = 1e6
HOLD_PRICE_ABS_MAX = 1e6


def external_models(store, *, trading_only: bool = False) -> list:
    """Select configured external models, optionally requiring active trading."""
    from app.services.quant_models import is_external_rebalance_model, is_model_trading

    return [model for model in store.list() if is_external_rebalance_model(model)
            and (not trading_only or is_model_trading(model))]


def scoring_preflight(data_dir, models: list, *, source: str = nn_resolver.LEGACY) -> dict | None:
    """Report missing inputs before evaluating an implementation."""
    if not models:
        return {"status": "no_models"}
    groups, unresolved = _resolve_weight_groups(Path(data_dir), models, source=source)
    if not groups:
        return {"status": "no_weights", "unresolved": unresolved,
                "note": "模型没有可读取的权重产物"}
    return None


def run_daily_scoring(data_dir, store, repo=None, depth_service=None) -> dict:
    missing = scoring_preflight(
        data_dir, external_models(store, trading_only=True), source=nn_resolver.current_source())
    if missing:
        return missing
    return nn_resolver.private_model_result(
        "bar_nn_server", "run_daily_scoring", data_dir, store, repo, depth_service)


def run_live_scoring_snapshot(data_dir, store) -> dict:
    from app.services import model_artifacts, scoring_networks

    networks = {entry.digest: entry.enabled for entry in scoring_networks.list_scoring_networks(data_dir)}
    models = [model for model in external_models(store) if networks.get(
        model_artifacts.digest_of(model, model_artifacts.BAR_NN_WEIGHTS), True)]
    missing = scoring_preflight(data_dir, models)
    if missing:
        return missing
    return nn_resolver.private_model_result(
        "bar_nn_server", "run_live_scoring_snapshot", data_dir, store)


def watch_positions(data_dir, store) -> dict:
    return nn_resolver.private_model_result(
        "bar_nn_server", "watch_positions", data_dir, store)


def market_exposure(repo, data_dir=None) -> tuple[float, dict]:
    return nn_resolver.private_model_callable("bar_nn_server", "market_exposure")(repo, data_dir)


def catchup_action(now, archive_exists: bool, last_day: str) -> str:
    return nn_resolver.private_model_callable("bar_nn_server", "catchup_action")(
        now, archive_exists, last_day)


def snapshot_day_key(day: str) -> str:
    """Return the date portion of an artifact name."""
    try:
        return date.fromisoformat(day).strftime("%Y%m%d")
    except (TypeError, ValueError):
        return ""


def save_live_score_snapshot(data_dir, day: str, hhmm: str, model_id: str, frame: dict,
                             why: dict | None = None, ema: dict | None = None, *,
                             rising: dict | None = None) -> dict:
    """Save score and annotation values supplied by a model provider."""
    import polars as pl

    from app.services.artifact_publisher import not_smaller_than, publish_parquet

    day8 = snapshot_day_key(day)
    if (not DEFAULT_ID_RE.fullmatch(model_id) or not day8
            or len(hhmm) != 4 or not hhmm.isascii() or not hhmm.isdigit()
            or not 0 <= int(hhmm[:2]) < 24 or not 0 <= int(hhmm[2:]) < 60):
        raise ValueError("打分快照的模型、日期或时刻无效")
    if not frame:
        return {"status": "no_data", "day": day, "time": hhmm}
    why, ema, rising = why or {}, ema or {}, rising or {}
    ranked = sorted(frame.items(), key=lambda item: -item[1][0])
    rows = [
        {"symbol": sym, "rank": i + 1, "raw_score": round(float(score), 5),
         "price": round(float(price), 3), "tradable": bool(tradable),
         "why": str(why.get(sym, "")), "ema_score": ema.get(sym),
         "rising": rising.get(sym)}
        for i, (sym, (score, price, tradable)) in enumerate(ranked)
    ]
    df = pl.DataFrame(rows, schema_overrides={"ema_score": pl.Float64, "rising": pl.Boolean})
    directory = _barnn_live_scores_dir(data_dir)
    result = publish_parquet(
        directory / f"{model_id}_{day8}_{hhmm}.parquet", df, guard=not_smaller_than(0.9),
        manifest={"day": day, "time": hhmm, "model_id": model_id, "rows": df.height},
    )
    if result.get("status") == "ok":
        prefix = f"{model_id}_"
        files = list(directory.glob(f"{prefix}????????_????.parquet"))
        days = sorted({path.stem[len(prefix):].split("_")[0] for path in files})
        stale = set(days[:-LIVE_KEEP_DAYS])
        for path in files:
            if path.stem[len(prefix):].split("_")[0] in stale:
                path.unlink(missing_ok=True)
    return result


def _barnn_dir(data_dir) -> Path:
    p = Path(data_dir) / "barnn"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _barnn_scores_dir(data_dir) -> Path:
    p = _barnn_dir(data_dir) / "scores"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_daily_scores(data_dir, day: str, model_id: str, frame_raw: dict, frame_m: dict,
                      why: dict | None = None) -> dict:
    import polars as pl

    from app.services.artifact_publisher import not_smaller_than, publish_parquet

    day8 = snapshot_day_key(day)
    if not DEFAULT_ID_RE.fullmatch(model_id) or not day8:
        raise ValueError("打分快照的模型或日期无效")
    why = why or {}
    ranked = sorted(frame_m.items(), key=lambda kv: -kv[1][0])
    rows = []
    for i, (sym, (ema_score, price, tradable)) in enumerate(ranked):
        raw = frame_raw.get(sym)
        rows.append({
            "symbol": sym, "rank": i + 1,
            "raw_score": round(float(raw[0]), 5) if raw else None,
            "ema_score": round(float(ema_score), 5),
            "price": round(float(price), 3), "tradable": bool(tradable),
            "why": str(why.get(sym, "")),
        })
    df = pl.DataFrame(rows)
    dst = _barnn_scores_dir(data_dir) / f"{model_id}_{day8}.parquet"

    scored_at = datetime.now().strftime("%H:%M")
    return publish_parquet(dst, df, guard=not_smaller_than(0.9),
                           manifest={"day": day, "model_id": model_id, "rows": df.height,
                                     "scored_at": scored_at})


def list_daily_score_dates(data_dir, model_id: str) -> list[str]:
    if not DEFAULT_ID_RE.fullmatch(model_id):
        return []
    out = []
    prefix = f"{model_id}_"
    for f in sorted(_barnn_scores_dir(data_dir).glob(f"{prefix}????????.parquet")):
        day = snapshot_day_key(f.stem[len(prefix):])
        if day:
            out.append(f"{day[:4]}-{day[4:6]}-{day[6:8]}")
    return out


def symbol_daily_history(data_dir, model_id: str, symbol: str,
                         days: int = 60) -> dict:
    import polars as pl
    sym = str(symbol or "").strip()
    if not sym:
        return {"symbol": "", "days": []}
    dates = list_daily_score_dates(data_dir, model_id)
    if not dates:
        return {"symbol": sym, "days": []}
    take = dates[-max(1, min(int(days or 60), 250)):]
    d = _barnn_scores_dir(data_dir)
    out = []
    for day in take:
        f = d / f"{model_id}_{day.replace('-', '')}.parquet"
        if not f.exists():
            continue
        try:

            row = (pl.scan_parquet(f).filter(pl.col("symbol") == sym)
                   .collect().to_dicts())
        except Exception as e:
            logger.debug("读每日快照失败 %s: %s", f.name, e)
            continue
        if not row:
            continue
        r = row[0]
        out.append({
            "date": day,
            "rank": int(r.get("rank") or 0) or None,
            "raw_score": r.get("raw_score"),
            "ema_score": r.get("ema_score"),
            "price": r.get("price"),
            "tradable": bool(r.get("tradable")) if r.get("tradable") is not None else None,
            "why": str(r.get("why") or ""),
        })
    return {"symbol": sym, "days": out}


def load_daily_scores(data_dir, model_id: str, day: str = "") -> dict:
    import polars as pl
    dates = list_daily_score_dates(data_dir, model_id)
    if not dates:
        return {"status": "no_data"}
    if day:
        if day not in dates:
            return {"status": "no_data", "day": day}
    else:
        day = dates[-1]
    f = _barnn_scores_dir(data_dir) / f"{model_id}_{day.replace('-', '')}.parquet"
    scored_at = ""

    from app.services.artifact_publisher import manifest_path
    mf = manifest_path(f)
    if mf.exists():
        try:
            scored_at = str(json.loads(mf.read_text(encoding="utf-8")).get("scored_at") or "")
        except (OSError, ValueError):
            pass
    return {"status": "ok", "day": day, "scored_at": scored_at, "df": pl.read_parquet(f)}


def load_kc50(data_dir) -> set[str]:
    p = Path(data_dir) / "kc50_constituents.json"
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return {str(c)[-6:] for c in (data.get("codes") or [])}
    except Exception:
        return set()


def allowed_universe(sym: str, kc50: set[str], data_dir=None,
                     capital: float | None = None) -> bool:
    from app.services import universe
    return universe.in_tradable(sym, data_dir=data_dir, capital=capital, kc50=kc50)


def norm_symbol(s, code2sym: dict) -> str:
    s = str(s)
    if "." in s and s[0].isdigit():
        code, ex = s.split(".")
        return f"{ex}.{code}"
    if "." not in s:
        return code2sym.get(s, s)
    return s


def _valid_num(v, *, max_abs: float, require_positive: bool = False) -> bool:
    if isinstance(v, bool) or not isinstance(v, int | float) or abs(v) > max_abs:
        return False
    return math.isfinite(v) and (v > 0 or not require_positive)


def save_ema_state(data_dir, state: dict) -> dict:
    ema = state.get("ema")
    hold = state.get("hold")
    holds = state.get("holds")
    last_day = str(state.get("last_day", ""))
    if not isinstance(ema, dict) or len(ema) > 20000 \
            or not all(_valid_num(v, max_abs=EMA_SCORE_ABS_MAX) for v in ema.values()):
        raise ValueError("state非法(需ema数值dict, ≤20000, 且为有限数值)")
    if holds is not None:
        if (not isinstance(holds, dict) or len(holds) > 40
                or not all(isinstance(h, dict) and len(h) <= 100
                           and all(_valid_num(v, max_abs=HOLD_PRICE_ABS_MAX,
                                               require_positive=True)
                                   for v in h.values())
                           for h in holds.values())):
            raise ValueError("state非法(holds需{model_id:{sym:px}}, ≤40档, 每档≤100, 价格须为正有限数)")
    if hold is not None and (not isinstance(hold, dict) or len(hold) > 100
                             or not all(_valid_num(v, max_abs=HOLD_PRICE_ABS_MAX,
                                                    require_positive=True)
                                        for v in hold.values())):
        raise ValueError("state非法(hold需数值dict, ≤100, 价格须为正有限数)")
    if hold is None and holds is None:
        raise ValueError("state非法(需hold或holds)")

    by_digest = state.get("ema_by_digest")
    if by_digest is not None:
        if (not isinstance(by_digest, dict) or len(by_digest) > 20
                or not all(isinstance(b, dict) and len(b) <= 20000
                           and all(_valid_num(v, max_abs=EMA_SCORE_ABS_MAX) for v in b.values())
                           for b in by_digest.values())):
            raise ValueError("state非法(ema_by_digest需{digest:{sym:score}}, 每桶≤20000, 且为有限数值)")
    payload = {"ema": ema, "last_day": last_day}
    if by_digest:
        payload["ema_by_digest"] = by_digest
    if state.get("ema_day"):
        payload["ema_day"] = str(state["ema_day"])
    if holds is not None:
        payload["holds"] = holds
    if hold is not None:
        payload["hold"] = hold
    from app.services.atomic_io import atomic_write_text

    path = _barnn_dir(data_dir) / "ema_state.json"
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, allow_nan=False))
    return {"ema": len(ema), "hold": len(hold or {}),
            "holds": {k: len(v) for k, v in (holds or {}).items()}, "last_day": last_day}


def archive_today_bars(data_dir) -> dict:
    import polars as pl
    src = Path(data_dir) / "today_min5.parquet"
    if not src.exists():
        return {"status": "no_today_file"}
    df = pl.read_parquet(src)
    day = str(df["datetime"].max())[:10]

    last_hm = str(df["datetime"].max())[11:16]
    if last_hm < "14:55":
        return {"status": "refused", "day": day,
                "note": f"末根bar={last_hm}非全天数据，拒绝归档"}
    dst = _barnn_dir(data_dir) / f"bars_{day.replace('-', '')}.parquet"

    from app.services.artifact_publisher import not_smaller_than, publish_parquet
    pub = publish_parquet(dst, df, guard=not_smaller_than(0.9),
                          manifest={"day": day, "last_bar": last_hm})
    if pub["status"] == "refused":
        return {"status": "refused", "day": day, "note": pub["reason"]}

    olds = sorted(_barnn_dir(data_dir).glob("bars_*.parquet"))
    for f in olds[:-LIVE_KEEP_DAYS]:
        f.unlink(missing_ok=True)

    return {"status": "ok", "day": day, "rows": df.height,
            "kept": min(len(olds), LIVE_KEEP_DAYS)}


def _resolve_weight_groups(dd: Path, models: list, *,
                           source: str = nn_resolver.LEGACY) -> tuple[dict, dict]:
    from app.services import model_artifacts as _ma
    groups: dict[str, dict] = {}
    unresolved: dict[str, str] = {}
    for m in models:
        try:
            wp = nn_resolver.resolve_weight_path(
                dd, m, _ma.BAR_NN_WEIGHTS, source=source)
        except _ma.ArtifactMissing as e:
            unresolved[m.id] = str(e)
            logger.error("模型 %s 的权重不可用: %s", m.id, e)
            continue
        key = nn_resolver.resolve_weight_digest(m, _ma.BAR_NN_WEIGHTS, source=source)
        groups.setdefault(key, {"path": wp, "models": []})["models"].append(m)
    return groups, unresolved


def network_id_of(models: list, digest: str = "") -> str:
    if digest:
        return f"net_{digest[:10]}"
    return f"net_legacy_{sorted(m.id for m in models)[0]}"


def list_nn_networks(data_dir, store) -> list[dict]:
    from app.services import model_artifacts as _ma
    from app.services import scoring_networks
    from app.services.quant_models import is_external_rebalance_model
    dd = Path(data_dir)
    models = [m for m in store.list() if is_external_rebalance_model(m)]
    scoring_networks.ensure_seeded(dd, store)
    enabled = scoring_networks.enabled_digests(dd)
    if not enabled:
        return []
    by_digest: dict[str, list] = {}
    for m in models:
        digest = _ma.digest_of(m, _ma.BAR_NN_WEIGHTS)
        if digest in enabled:
            by_digest.setdefault(digest, []).append(m)

    dated: list[tuple[str, dict]] = []
    for digest in enabled:
        ms = sorted(by_digest.get(digest, []), key=lambda m: m.id)
        entry = scoring_networks.get(dd, digest)
        sort_key = (entry.trained_at or entry.created_at) if entry else ""
        dated.append((sort_key, {
            "network_id": (entry.network_id if entry and entry.network_id
                           else network_id_of(ms, digest) if ms else f"net_{digest[:10]}"),
            "model_ids": [m.id for m in ms],
            "model_names": [m.name for m in ms],
            "label": entry.label if entry else "",
            "note": entry.note if entry else "",
            "trained_at": entry.trained_at if entry else "",
            "params_total": entry.params_total if entry else None,
        }))

    dated.sort(key=lambda x: (x[0], x[1]["network_id"]))
    return [entry for _, entry in dated]


def _barnn_live_scores_dir(data_dir) -> Path:
    p = _barnn_dir(data_dir) / "live_scores"
    p.mkdir(parents=True, exist_ok=True)
    return p


def list_live_score_days(data_dir, network_id: str) -> list[str]:
    if not DEFAULT_ID_RE.fullmatch(network_id):
        return []
    prefix = f"{network_id}_"
    days = set()
    for f in _barnn_live_scores_dir(data_dir).glob(f"{prefix}*.parquet"):
        d8 = f.stem[len(prefix):].split("_")[0]
        if len(d8) == 8 and snapshot_day_key(d8):
            days.add(f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}")
    return sorted(days)


def list_live_score_times(data_dir, model_id: str, day: str) -> list[str]:
    day8 = snapshot_day_key(day)
    if not DEFAULT_ID_RE.fullmatch(model_id) or not day8:
        return []
    prefix = f"{model_id}_{day8}_"
    out = []
    for f in sorted(_barnn_live_scores_dir(data_dir).glob(f"{prefix}*.parquet")):
        hhmm = f.stem[len(prefix):]
        if len(hhmm) == 4 and hhmm.isdigit():
            out.append(hhmm)
    return sorted(out)


def load_live_scores(data_dir, model_id: str, day: str, hhmm: str = "") -> dict:
    import polars as pl
    times = list_live_score_times(data_dir, model_id, day)
    if not times:
        return {"status": "no_data"}
    if hhmm:
        if hhmm not in times:
            return {"status": "no_data", "time": hhmm}
    else:
        hhmm = times[-1]
    f = _barnn_live_scores_dir(data_dir) / f"{model_id}_{snapshot_day_key(day)}_{hhmm}.parquet"
    return {"status": "ok", "day": day, "time": hhmm, "df": pl.read_parquet(f)}


def _timeline_frame_cached(f) -> dict | None:
    import json as _json

    import polars as pl
    try:
        st = f.stat()
        key = [st.st_mtime_ns, st.st_size]
    except OSError:
        return None
    sc = f.with_suffix(f.suffix + ".frame.json")
    try:
        obj = _json.loads(sc.read_text(encoding="utf-8"))
        if obj.get("src_key") == key:
            return {k: v for k, v in obj.items() if k != "src_key"}
    except (OSError, ValueError):
        pass
    try:
        df = pl.read_parquet(f)
    except Exception:
        return None
    s = df["raw_score"]
    has_why = "why" in df.columns
    has_ema = "ema_score" in df.columns and "rising" in df.columns
    top = df.sort("rank").head(_FRAME_TOP_MAX)
    hhmm = f.stem.rsplit("_", 1)[-1]
    frame = {
        "time": hhmm,
        "scorable": int(df.height),
        "tradable": int(df["tradable"].sum()) if "tradable" in df.columns else None,
        "p10": round(float(s.quantile(0.10) or 0), 5),
        "p25": round(float(s.quantile(0.25) or 0), 5),
        "median": round(float(s.median() or 0), 5),
        "p75": round(float(s.quantile(0.75) or 0), 5),
        "p90": round(float(s.quantile(0.90) or 0), 5),
        "mean": round(float(s.mean() or 0), 5),

        "top": [{"symbol": r["symbol"], "rank": r["rank"],
                 "raw_score": r["raw_score"], "price": r["price"],
                 "tradable": r["tradable"],
                 "why": (r.get("why") or "") if has_why else "",
                 "ema_score": r.get("ema_score") if has_ema else None,
                 "rising": r.get("rising") if has_ema else None}
                for r in top.to_dicts()],
        "rising_count": (int(df["rising"].sum())
                         if has_ema and df["rising"].is_not_null().any() else None),
    }
    try:
        tmp = sc.with_suffix(".tmp")
        tmp.write_text(_json.dumps({"src_key": key, **frame}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(sc)
    except OSError:
        pass
    return frame


def live_scores_timeline(data_dir, model_id: str, day: str, top_n: int = 20) -> dict:
    times = list_live_score_times(data_dir, model_id, day)
    if not times:
        return {"status": "no_data", "day": day, "frames": []}
    d = _barnn_live_scores_dir(data_dir)
    frames = []
    for hhmm in times:
        f = d / f"{model_id}_{snapshot_day_key(day)}_{hhmm}.parquet"
        frame = _timeline_frame_cached(f)
        if frame is None:
            continue

        frames.append({**frame, "top": frame["top"][:max(1, top_n)]})
    return {"status": "ok" if frames else "no_data", "day": day,
            "times": [f["time"] for f in frames], "frames": frames}
