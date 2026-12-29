'模型外部产物(权重等)的声明、解析与打包'
from __future__ import annotations

import base64
import hashlib
import logging
from pathlib import Path

from app.services import artifact_store

logger = logging.getLogger(__name__)


BAR_NN_WEIGHTS = "bar_nn_weights.npz"

_ARTIFACTS_BY_KIND: dict[str, tuple[str, ...]] = {
    "bar_nn_portfolio": (BAR_NN_WEIGHTS,),
}


_ALLOWED_ARTIFACT_NAMES: frozenset[str] = frozenset(
    name for names in _ARTIFACTS_BY_KIND.values() for name in names
)


class ArtifactMissing(RuntimeError):
    """模型依赖的产物取不到 —— 调用方**必须**当失败处理, 不许找替代品顶上。"""


def required_artifacts(model) -> tuple[str, ...]:
    """该模型依赖的外部产物文件名。无外部依赖(进化/基座/GBDT)返回空。"""
    params = getattr(getattr(model, "genome", None), "params", None) or {}
    kind = str(params.get("model_kind") or "")
    if kind in _ARTIFACTS_BY_KIND:
        return _ARTIFACTS_BY_KIND[kind]
    # 前向兼容: 用 engine 也能判(与 is_external_rebalance_model 同口径)
    from app.services.quant_models import is_external_rebalance_model
    if is_external_rebalance_model(model):
        return _ARTIFACTS_BY_KIND["bar_nn_portfolio"]
    return ()


def digest_of(model, name: str) -> str:
    """模型声明的产物 digest; 存量模型返回空串。"""
    return str((getattr(model, "artifact_digests", None) or {}).get(name) or "")


def resolve_path(data_dir, model, name: str) -> Path:
    '模型 → 它那份产物在本机的路径'
    sha = digest_of(model, name)
    mid = getattr(model, "id", "?")
    if sha:
        p = artifact_store.path_for(data_dir, sha)
        if not p.exists():
            raise ArtifactMissing(
                f"模型 {mid} 声明的产物 {name}(digest {sha[:12]})不在产物库中。"
                f"**不回落到 {name} 旧文件** —— 那是另一份权重, 用它打分等于换了个模型。"
                f"请从备份导入该产物, 或确认这个模型是否还该运行。")
        return p
    legacy = Path(data_dir) / name
    logger.warning("模型 %s 没有 %s 的 digest(存量, 未迁移), 回落全局旧文件 %s",
                   mid, name, legacy)
    if not legacy.exists():
        raise ArtifactMissing(f"模型 {mid} 无 digest 且旧文件 {legacy} 不存在")
    return legacy


def _digest(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _entry(data_dir, model, name: str) -> dict:
    """单个(模型, 产物)在本机的状态。`source` 区分 store/legacy, 供排查用。"""
    sha = digest_of(model, name)
    if sha:
        p = artifact_store.path_for(data_dir, sha)
        if p.exists():
            return {"name": name, "found": True, "bytes": p.stat().st_size,
                    "sha256": sha, "source": "store", "path": p}
        return {"name": name, "found": False, "sha256": sha, "source": "store",
                "note": "digest 指向的产物不在库中, 该模型**无法运行**"}
    p = Path(data_dir) / name
    if p.exists():
        return {"name": name, "found": True, "bytes": p.stat().st_size,
                "sha256": _digest(p), "source": "legacy", "path": p}
    return {"name": name, "found": False, "source": "legacy"}


def describe(data_dir, model) -> list[dict]:
    """列出该模型依赖的产物及其在本机的状态(不含内容)。"""
    out = []
    for name in required_artifacts(model):
        e = _entry(data_dir, model, name)
        e.pop("path", None)
        out.append(e)
    return out


def collect(data_dir, models, *, include_content: bool = False) -> dict:
    '汇总一批模型的产物'
    seen: dict[str, dict[str, dict]] = {}      # name -> {sha: entry}
    order: list[str] = []
    missing: dict[str, dict] = {}
    for m in models:
        for name in required_artifacts(m):
            e = _entry(data_dir, m, name)
            if name not in seen:
                seen[name] = {}
                order.append(name)
            if not e["found"]:
                missing.setdefault(name, {"found": False})
                logger.warning("模型产物缺失, 备份将不完整: %s(模型 %s)",
                               name, getattr(m, "id", "?"))
                continue
            sha = e["sha256"]
            if sha in seen[name]:
                continue
            info = {"found": True, "bytes": e["bytes"], "sha256": sha}
            if include_content:
                info["b64"] = base64.b64encode(e["path"].read_bytes()).decode("ascii")
            seen[name][sha] = info
    bundle: dict[str, dict] = {}
    for name in sorted(order):
        variants = list(seen[name].values())
        if not variants:
            bundle[name] = missing.get(name, {"found": False})
            continue
        head, rest = variants[0], variants[1:]
        bundle[name] = {**head, **({"variants": rest} if rest else {})}
    return bundle


def _plan_one(name: str, info: dict, plan: dict) -> None:
    '校验单份内容并挂进计划'
    b64 = (info or {}).get("b64")
    if not b64:
        return
    try:
        raw = base64.b64decode(b64)
    except Exception as e:
        plan["errors"].append(f"{name}: base64 解码失败 {e}")
        return
    want = str((info or {}).get("sha256") or "")
    got = hashlib.sha256(raw).hexdigest()
    if want and got != want:
        plan["errors"].append(f"{name}: sha256 不符(包内声明 {want[:12]}, 实际 {got[:12]})")
        return
    plan["puts"].append({"name": name, "raw": raw, "sha256": got})


def plan_restore(data_dir, bundle: dict) -> dict:
    '**只校验不落盘**, 产出"要入库哪些产物"的计划'
    plan: dict = {"data_dir": str(data_dir), "puts": [], "skipped": [], "errors": []}
    for name, info in (bundle or {}).items():
        # 白名单是主闸: 名字必须是本表声明过的产物。内容寻址之后它不再是"防路径穿越"的
        # 唯一依靠(路径由内容决定), 但**必须保留**: 不在表里的名字要明确报出来, 静默跳过
        # 等于骗人 —— 恢复备份的人会以为产物已经还原。
        if name not in _ALLOWED_ARTIFACT_NAMES:
            plan["errors"].append(f"{name}: 不是已声明的模型产物, 拒绝写入(可能是路径穿越)")
            continue
        _plan_one(name, info, plan)
        for v in (info or {}).get("variants") or []:
            _plan_one(name, v, plan)
    # 已在库中的直接算幂等跳过(内容相同 → 本来就是同一份文件)。
    # digest 仍要留下: 导入方要靠它给模型写 artifact_digests —— 少了这一步,
    # "库里已经有这份权重"的导入会得到一个没有 digest 的模型(=又一个跑不起来的空壳)。
    keep: list[dict] = []
    plan["skipped_digests"] = {}
    for w in plan["puts"]:
        if artifact_store.exists(data_dir, w["sha256"]):
            plan["skipped"].append(w["name"])
            plan["skipped_digests"].setdefault(w["name"], w["sha256"])
        else:
            keep.append(w)
    plan["puts"] = keep
    return plan


def apply_restore(plan: dict) -> dict:
    '把 `plan_restore` 的计划入库'
    dd = plan.get("data_dir")
    n: dict = {"written": [], "skipped": list(plan.get("skipped") or []),
               "errors": list(plan.get("errors") or []), "digests": {}}
    for w in plan.get("puts") or []:
        try:
            sha = artifact_store.put(dd, w["raw"])
            n["written"].append(w["name"])
            n["digests"].setdefault(w["name"], sha)
        except Exception as e:
            n["errors"].append(f"{w['name']}: 入库失败 {e}")
    # 幂等跳过的那些也要能回填 digest, 否则"库里已有这份权重"的导入会拿不到 digest
    for w in plan.get("puts") or []:
        n["digests"].setdefault(w["name"], w["sha256"])
    for name, sha in (plan.get("skipped_digests") or {}).items():
        n["digests"].setdefault(name, sha)
    return n


def restore(data_dir, bundle: dict) -> dict:
    '把导入包里的产物存进产物库, 逐个校验 sha256'
    plan = plan_restore(data_dir, bundle)
    if plan["errors"]:
        return {"written": [], "skipped": plan["skipped"], "errors": plan["errors"],
                "digests": {}}
    return apply_restore(plan)


def attach_digests(model, digests: dict[str, str]) -> None:
    '给刚导入的模型补上产物 digest(包里没自带 digest 的老备份才需要)'
    if getattr(model, "artifact_digests", None) is None:
        model.artifact_digests = {}
    for name in required_artifacts(model):
        if model.artifact_digests.get(name):
            continue
        sha = digests.get(name)
        if sha:
            model.artifact_digests[name] = sha


def completeness(data_dir, models) -> dict:
    """备份完整性摘要: 哪些模型因缺产物而**恢复不出来**。"""
    missing_by_model = {}
    for m in models:
        miss = [a["name"] for a in describe(data_dir, m) if not a["found"]]
        if miss:
            missing_by_model[getattr(m, "id", "?")] = miss
    return {"complete": not missing_by_model,
            "incomplete_models": missing_by_model}
