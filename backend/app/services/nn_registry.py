"""Network and strategy metadata, references, and compatibility checks."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services.atomic_io import atomic_write_text, path_lock

SCHEMA_VERSION = 1

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _server_default_ranks() -> tuple[int, int]:
    from app.services.nn_resolver import default_ranks
    return default_ranks()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")

CANONICAL_FIELDS = ("in_rank", "out_rank", "buy_gate", "position_sizing",
                    "holding_days", "max_positions", "max_exposure_pct", "stop_loss")


def canonical_strategy(raw: dict) -> dict:
    ir = raw.get("in_rank")
    orank = raw.get("out_rank")
    if ir is None or orank is None:
        default_in, default_out = _server_default_ranks()
        ir = default_in if ir is None else ir
        orank = default_out if orank is None else orank
    return {
        "in_rank": int(ir),
        "out_rank": int(orank),
        "buy_gate": raw.get("buy_gate") or "none",
        "position_sizing": raw["position_sizing"],
        "holding_days": raw["holding_days"],
        "max_positions": raw["max_positions"],
        "max_exposure_pct": raw["max_exposure_pct"],
        "stop_loss": raw.get("stop_loss"),
    }


def strategy_id(canon: dict) -> str:
    return "st_" + hashlib.sha256(
        json.dumps(canon, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def network_id(artifact_sha: str) -> str:
    if not artifact_sha:
        raise ValueError("artifact_sha 不能为空 —— 它是网络的 dedup key")
    return f"net_{artifact_sha}"


def network_display_id(artifact_sha: str) -> str:
    return f"net_{artifact_sha[:10]}"

ALLOWED_TRANSITIONS: frozenset[tuple[str, str]] = frozenset({
    ("training", "pending_eval"),
    ("pending_eval", "qualified"),
    ("pending_eval", "rejected"),
    ("qualified", "retired"),
})

CAN_CREATE_RUN: frozenset[str] = frozenset({"qualified"})
NETWORK_STATUSES = ("training", "pending_eval", "qualified", "rejected", "retired")


def can_transition(src: str, dst: str) -> bool:
    return (src, dst) in ALLOWED_TRANSITIONS


def can_create_run(network_status: str) -> bool:
    return network_status in CAN_CREATE_RUN


def compatible(iface: dict, contract: dict) -> tuple[bool, str]:
    if iface.get("output") != contract.get("output"):
        return False, f"输出语义不符: {iface.get('output')} vs {contract.get('output')}"
    if iface.get("frequency") != contract.get("frequency"):
        return False, "数据频率不符"
    if iface.get("universe") not in (contract.get("universe_compatible") or []):
        return False, f"训练宇宙 {iface.get('universe')} 不在策略可接受范围"
    if (str(iface.get("version", "")).split(".")[0]
            != str(contract.get("version", "")).split(".")[0]):
        return False, "接口主版本不符"

    return True, ""

IMMUTABLE_AFTER: frozenset[str] = frozenset({"running", "active", "archived"})
BOUND_FIELDS = ("network_id", "strategy_id", "initial_capital")


def binding_writable(run_status: str, field_name: str) -> bool:
    if field_name not in BOUND_FIELDS:
        return True
    return run_status not in IMMUTABLE_AFTER


@dataclass
class Network:

    id: str
    artifact_sha: str
    display_id: str = ""
    kind: str = "bar_cnn"
    n_members: int = 1
    interface: dict = field(default_factory=dict)
    protocol: dict = field(default_factory=dict)
    evaluations: list = field(default_factory=list)
    latest_evaluation: str = ""
    status: str = "pending_eval"
    note: str = ""
    created_at: str = ""
    updated_at: str = ""
    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> dict:
        return {
            "schema_version": self.schema_version, "id": self.id,
            "display_id": self.display_id or network_display_id(self.artifact_sha),
            "artifact_sha": self.artifact_sha, "kind": self.kind,
            "n_members": self.n_members, "interface": self.interface,
            "protocol": self.protocol, "evaluations": self.evaluations,
            "latest_evaluation": self.latest_evaluation, "status": self.status,
            "note": self.note, "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_json(cls, d: dict) -> Network:
        _check_schema_version(d, "Network")
        return cls(
            id=d["id"], artifact_sha=d["artifact_sha"],
            display_id=d.get("display_id", ""), kind=d.get("kind", "bar_cnn"),
            n_members=d.get("n_members", 1), interface=d.get("interface") or {},
            protocol=d.get("protocol") or {}, evaluations=d.get("evaluations") or [],
            latest_evaluation=d.get("latest_evaluation", ""),
            status=d.get("status", "pending_eval"), note=d.get("note", ""),
            created_at=d.get("created_at", ""), updated_at=d.get("updated_at", ""),
            schema_version=d.get("schema_version", SCHEMA_VERSION),
        )


@dataclass
class Strategy:

    id: str
    params: dict
    revision: int = 1
    name: str = ""
    kind: str = "bar_nn_portfolio"
    position_sizing: str = "equal"
    holding_days: int = 5
    max_positions: int = 5
    max_exposure_pct: float = 1.0
    stop_loss: float | None = None
    input_contract: dict = field(default_factory=dict)
    status: str = "active"
    supersedes: str = ""
    created_at: str = ""
    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> dict:
        return {
            "schema_version": self.schema_version, "id": self.id,
            "revision": self.revision, "name": self.name, "kind": self.kind,
            "params": self.params, "position_sizing": self.position_sizing,
            "holding_days": self.holding_days, "max_positions": self.max_positions,
            "max_exposure_pct": self.max_exposure_pct, "stop_loss": self.stop_loss,
            "input_contract": self.input_contract, "status": self.status,
            "supersedes": self.supersedes, "created_at": self.created_at,
        }

    @classmethod
    def from_json(cls, d: dict) -> Strategy:
        _check_schema_version(d, "Strategy")
        return cls(
            id=d["id"], params=d.get("params") or {}, revision=d.get("revision", 1),
            name=d.get("name", ""), kind=d.get("kind", "bar_nn_portfolio"),
            position_sizing=d.get("position_sizing", "equal"),
            holding_days=d.get("holding_days", 5),
            max_positions=d.get("max_positions", 5),
            max_exposure_pct=d.get("max_exposure_pct", 1.0),
            stop_loss=d.get("stop_loss"), input_contract=d.get("input_contract") or {},
            status=d.get("status", "active"), supersedes=d.get("supersedes", ""),
            created_at=d.get("created_at", ""),
            schema_version=d.get("schema_version", SCHEMA_VERSION),
        )


def _check_schema_version(d: dict, what: str) -> None:
    v = d.get("schema_version")
    if v is None:
        raise ValueError(f"{what} 缺少 schema_version —— 拒绝加载(不猜格式)")
    if not isinstance(v, int) or v > SCHEMA_VERSION:
        raise ValueError(
            f"{what} schema_version={v!r} 高于本代码支持的 {SCHEMA_VERSION} —— "
            "拒绝加载(降级读新格式会静默丢字段)")


class _JsonDirStore:

    subdir = ""
    entity = ""

    def __init__(self, data_dir: str | Path) -> None:
        self.dir = Path(data_dir) / self.subdir
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, ent_id: str) -> Path:
        if not isinstance(ent_id, str) or not _ID_RE.fullmatch(ent_id):
            raise ValueError(
                f"非法 {self.entity} id(只允许字母/数字/_/-, 1~80 位): {ent_id!r}")
        p = self.dir / f"{ent_id}.json"
        if not p.resolve().is_relative_to(self.dir.resolve()):
            raise ValueError(f"{self.entity} id 解析后落在目录之外: {ent_id!r}")
        return p

    def _write(self, ent_id: str, payload: dict) -> None:
        p = self._path(ent_id)
        with path_lock(p):
            atomic_write_text(p, json.dumps(payload, ensure_ascii=False, indent=2))

    def _read(self, ent_id: str) -> dict | None:
        p = self._path(ent_id)
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def ids(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json"))

    def exists(self, ent_id: str) -> bool:
        return self._path(ent_id).exists()


class NetworkStore(_JsonDirStore):
    subdir = "nn_networks"
    entity = "Network"

    def save(self, net: Network) -> Network:
        if net.status not in NETWORK_STATUSES:
            raise ValueError(f"未知 Network 状态: {net.status!r}")
        now = _now()
        net.created_at = net.created_at or now
        net.updated_at = now
        net.display_id = net.display_id or network_display_id(net.artifact_sha)
        self._write(net.id, net.to_json())
        return net

    def get(self, net_id: str) -> Network | None:
        d = self._read(net_id)
        return Network.from_json(d) if d is not None else None

    def list(self) -> list[Network]:
        return [n for n in (self.get(i) for i in self.ids()) if n is not None]

    def transition(self, net_id: str, dst: str) -> Network:
        p = self._path(net_id)
        with path_lock(p):
            d = self._read(net_id)
            if d is None:
                raise ValueError(f"Network 不存在: {net_id}")
            net = Network.from_json(d)
            if net.status == dst:
                return net
            if not can_transition(net.status, dst):
                raise ValueError(
                    f"非法状态转换 {net.status}→{dst}"
                    + ("(要复活必须重新评估, 走新 Evaluation)"
                       if dst == "qualified" else ""))
            net.status = dst
            net.updated_at = _now()
            atomic_write_text(p, json.dumps(net.to_json(), ensure_ascii=False, indent=2))
            return net


class StrategyStore(_JsonDirStore):
    subdir = "nn_strategies"
    entity = "Strategy"

    def save(self, st: Strategy) -> Strategy:
        expect = strategy_id(canonical_strategy({
            **st.params,
            "position_sizing": st.position_sizing,
            "holding_days": st.holding_days,
            "max_positions": st.max_positions,
            "max_exposure_pct": st.max_exposure_pct,
            "stop_loss": st.stop_loss,
        }))
        if st.id != expect:
            raise ValueError(
                f"Strategy id 与参数不自洽: 给的是 {st.id}, 按内容算应为 {expect} —— "
                "改参数必须产生新 id(契约 §2), 不许原地覆盖")
        st.created_at = st.created_at or _now()
        self._write(st.id, st.to_json())
        return st

    def get(self, st_id: str) -> Strategy | None:
        d = self._read(st_id)
        return Strategy.from_json(d) if d is not None else None

    def list(self) -> list[Strategy]:
        return [s for s in (self.get(i) for i in self.ids()) if s is not None]


def check_run_refs(run: dict, nets: NetworkStore, sts: StrategyStore) -> None:
    nid, sid = run.get("network_id"), run.get("strategy_id")
    if not nid or not nets.exists(nid):
        raise ValueError(f"Run.network_id 悬空: {nid!r} 在 Network 库中不存在")
    if not sid or not sts.exists(sid):
        raise ValueError(f"Run.strategy_id 悬空: {sid!r} 在 Strategy 库中不存在")


def extract_from_legacy(models: list[dict], *,
                        network_status: dict[str, str] | None = None,
                        ) -> tuple[dict[str, Network], dict[str, Strategy], dict[str, dict]]:
    """Import legacy metadata using the provider that owns its contract."""
    from app.services.nn_resolver import private_model_callable
    return private_model_callable("nn_registry", "extract_from_legacy")(
        models, network_status=network_status)


def materialized_fields(raw: dict) -> dict[str, Any]:
    if raw.get("in_rank") is not None and raw.get("out_rank") is not None:
        return {}
    din, dout = _server_default_ranks()
    out: dict[str, Any] = {}
    if raw.get("in_rank") is None:
        out["in_rank"] = din
    if raw.get("out_rank") is None:
        out["out_rank"] = dout
    return out
