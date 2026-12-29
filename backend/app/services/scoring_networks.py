"""Registry of scoring networks, keyed by artifact digest."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services.atomic_io import atomic_write_text, path_lock

SCHEMA_VERSION = 1


def _now() -> str:

    return datetime.now(UTC).isoformat()


@dataclass
class ScoringNetwork:
    digest: str
    network_id: str = ""
    enabled: bool = True

    label: str = ""

    note: str = ""

    trained_at: str = ""

    params_total: int | None = None
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(d: dict[str, Any]) -> ScoringNetwork:
        return ScoringNetwork(
            digest=str(d["digest"]),
            network_id=str(d.get("network_id", "")),
            enabled=bool(d.get("enabled", True)),
            label=str(d.get("label", "")),
            note=str(d.get("note", "")),
            trained_at=str(d.get("trained_at", "")),
            params_total=(int(d["params_total"])
                          if d.get("params_total") is not None else None),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
        )


def _registry_path(data_dir) -> Path:
    return Path(data_dir) / "scoring_networks.json"


def _load(data_dir) -> dict[str, ScoringNetwork]:
    p = _registry_path(data_dir)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:

        return {}
    if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
        return {}
    items = raw.get("networks", {})
    if not isinstance(items, dict):
        return {}
    out: dict[str, ScoringNetwork] = {}
    for k, v in items.items():
        if isinstance(v, dict):
            try:
                out[k] = ScoringNetwork.from_json(v)
            except (KeyError, ValueError, TypeError):
                continue
    return out


def _save(data_dir, entries: dict[str, ScoringNetwork]) -> None:
    payload = {"schema_version": SCHEMA_VERSION,
               "networks": {k: v.to_json() for k, v in entries.items()}}
    atomic_write_text(_registry_path(data_dir),
                       json.dumps(payload, ensure_ascii=False, indent=2))


def list_scoring_networks(data_dir) -> list[ScoringNetwork]:
    return list(_load(data_dir).values())


def enabled_digests(data_dir) -> set[str]:
    return {d for d, e in _load(data_dir).items() if e.enabled}


def get(data_dir, digest: str) -> ScoringNetwork | None:
    return _load(data_dir).get(digest)


def find_by_network_id(data_dir, network_id: str) -> ScoringNetwork | None:
    for entry in _load(data_dir).values():
        if entry.network_id == network_id:
            return entry
    return None


def register(data_dir, digest: str, *, network_id: str = "", label: str = "",
             note: str = "", trained_at: str = "",
             params_total: int | None = None, enabled: bool = True) -> ScoringNetwork:
    if digest is None:
        raise ValueError("digest 不能是 None")
    with path_lock(_registry_path(data_dir)):
        entries = _load(data_dir)
        existing = entries.get(digest)
        if existing is not None:
            return existing
        entry = ScoringNetwork(digest=digest, network_id=network_id, enabled=enabled,
                               label=label, note=note, trained_at=trained_at,
                               params_total=params_total)
        entries[digest] = entry
        _save(data_dir, entries)
        return entry


def update(data_dir, digest: str, *, label: str | None = None,
           note: str | None = None, enabled: bool | None = None) -> ScoringNetwork:
    with path_lock(_registry_path(data_dir)):
        entries = _load(data_dir)
        entry = entries.get(digest)
        if entry is None:
            raise KeyError(f"网络 digest={digest[:16]}… 未登记, 无法修改")
        if label is not None:
            entry.label = label
        if note is not None:
            entry.note = note
        if enabled is not None:
            entry.enabled = enabled
        entry.updated_at = _now()
        entries[digest] = entry
        _save(data_dir, entries)
        return entry


def ensure_seeded(data_dir, store) -> list[str]:
    from app.services import model_artifacts as _ma
    from app.services.quant_models import is_external_rebalance_model

    models = [m for m in store.list() if is_external_rebalance_model(m)]
    by_digest: dict[str, list] = {}
    for m in models:

        digest = _ma.digest_of(m, _ma.BAR_NN_WEIGHTS)
        by_digest.setdefault(digest, []).append(m)

    from app.services.bar_nn_server import network_id_of
    existing = set(_load(data_dir).keys())

    ordered_digests = sorted(
        by_digest.keys(),
        key=lambda d: min((m.created_at for m in by_digest[d]), default=""))
    newly: list[str] = []
    for digest in ordered_digests:
        ms = by_digest[digest]
        if digest in existing:
            continue
        ms_sorted = sorted(ms, key=lambda m: m.id)
        trained_at, params_total = "", None
        for m in ms_sorted:
            lin = getattr(m, "lineage", None) or {}
            if not trained_at and lin.get("trained_at"):
                trained_at = str(lin["trained_at"])
            if params_total is None and lin.get("params_total") is not None:
                try:
                    params_total = int(lin["params_total"])
                except (TypeError, ValueError):
                    pass
        label = min((m.name for m in ms_sorted), key=len) if ms_sorted else ""
        register(data_dir, digest, network_id=network_id_of(ms_sorted, digest),
                 label=label, trained_at=trained_at, params_total=params_total,
                 enabled=True)
        newly.append(digest)
    return newly
