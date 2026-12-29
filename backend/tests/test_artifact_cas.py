from __future__ import annotations

import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.services import artifact_store
from app.services import model_artifacts as ma
from app.services.quant_models import Genome, ModelStore, QuantModel

WEIGHTS = "bar_nn_weights.npz"
LIVE = b"\x93NUMPY-live-weights-v1"
OTHER = b"\x93NUMPY-imported-weights-v2"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _nn_model(mid="m_nn", **kw) -> QuantModel:
    return QuantModel(id=mid, name=kw.pop("name", mid), source="nn",
                      genome=Genome(strategy_id="bar_nn_portfolio",
                                    params={"engine": "external_rebalance",
                                            "model_kind": "bar_nn_portfolio"},
                                    holding_days=5, max_positions=30),
                      initial_capital=300_000.0, **kw)


def _bundle(raw: bytes, name: str = WEIGHTS) -> dict:
    return {name: {"found": True, "bytes": len(raw), "sha256": _sha(raw),
                   "b64": base64.b64encode(raw).decode("ascii")}}


def _dd(tmp_path, legacy: bytes | None = LIVE):
    dd = tmp_path / "data"
    dd.mkdir(exist_ok=True)
    if legacy is not None:
        (dd / WEIGHTS).write_bytes(legacy)
    return dd


def test_missing_digest_target_raises_not_falls_back(tmp_path):
    '模型声明了 digest 但产物不在库里 → 抛 ArtifactMissing'
    dd = _dd(tmp_path)
    m = _nn_model()
    m.artifact_digests = {WEIGHTS: _sha(OTHER)}

    with pytest.raises(ma.ArtifactMissing):
        ma.resolve_path(dd, m, WEIGHTS)


def test_digest_present_reads_from_store_not_legacy_file(tmp_path):
    """有 digest → 读 artifact store 那份, 与 data/ 根目录的旧文件无关。"""
    dd = _dd(tmp_path)
    sha = artifact_store.put(dd, OTHER)
    m = _nn_model()
    m.artifact_digests = {WEIGHTS: sha}

    p = ma.resolve_path(dd, m, WEIGHTS)
    assert p.read_bytes() == OTHER
    assert p != dd / WEIGHTS


def test_no_digest_falls_back_to_legacy_with_warning(tmp_path, caplog):
    """存量模型(迁移前没有 digest)才回落, 且必须留一条 warning。"""
    dd = _dd(tmp_path)
    m = _nn_model()
    assert m.artifact_digests == {}

    with caplog.at_level("WARNING"):
        p = ma.resolve_path(dd, m, WEIGHTS)
    assert p == dd / WEIGHTS and p.read_bytes() == LIVE
    assert any("digest" in r.message or "回落" in r.message for r in caplog.records), \
        "存量回落必须留痕, 否则没人知道还有多少模型没迁"


def test_no_digest_and_no_legacy_file_raises(tmp_path):
    dd = _dd(tmp_path, legacy=None)
    with pytest.raises(ma.ArtifactMissing):
        ma.resolve_path(dd, _nn_model(), WEIGHTS)


def test_scoring_returns_no_weights_when_digest_dangling(tmp_path):
    """端到端: 打分 job 遇到悬空 digest → `no_weights`, **不调仓**。"""
    from app.services import bar_nn_server as srv
    dd = _dd(tmp_path)
    m = _nn_model(status="running")
    m.artifact_digests = {WEIGHTS: _sha(OTHER)}

    res = srv.run_daily_scoring(dd, SimpleNamespace(list=lambda: [m]), repo=None)

    assert res["status"] == "no_weights", res
    assert m.id in str(res.get("unresolved") or res)


def test_neurons_returns_no_weights_when_digest_dangling(tmp_path):
    """第二个加载点(神经元透视)同样不许回落 —— 它最容易漏。"""
    from app.services.bar_nn_neurons import export_neurons
    dd = _dd(tmp_path)
    m = _nn_model(status="running")
    m.artifact_digests = {WEIGHTS: _sha(OTHER)}

    res = export_neurons(dd, store=SimpleNamespace(list=lambda: [m]))
    assert res["status"] == "no_weights", res


def _run_task(monkeypatch, dd, body: dict) -> dict:
    from app.api import remote
    monkeypatch.setattr(remote, "_check", lambda *a, **k: None)
    req = SimpleNamespace(
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(
            repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(dd))),
            strategy_engine=None)))
    return remote.run_task(req, body)


def test_import_two_different_weights_coexist(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    live_sha = artifact_store.put(dd, LIVE)
    live = _nn_model("m_live", name="演示组合", status="running")
    live.artifact_digests = {WEIGHTS: live_sha}
    st.save(live)

    imported = _nn_model("m_import", name="导入的").to_json()
    r = _run_task(monkeypatch, dd, {"task": "import_native", "models": [imported],
                                    "artifacts": _bundle(OTHER)})

    assert r["imported"] == 1 and not r["incomplete_models"], r
    got = st.get("m_import")
    assert got.artifact_digests[WEIGHTS] == _sha(OTHER)

    assert st.get("m_live").artifact_digests[WEIGHTS] == live_sha
    assert artifact_store.read(dd, live_sha) == LIVE

    assert sorted(artifact_store.list_digests(dd)) == sorted([live_sha, _sha(OTHER)])


def test_import_same_content_reuses_one_file(tmp_path, monkeypatch):
    dd = _dd(tmp_path)
    artifact_store.put(dd, LIVE)
    _run_task(monkeypatch, dd, {"task": "import_native",
                                "models": [_nn_model("m_same").to_json()],
                                "artifacts": _bundle(LIVE)})
    assert artifact_store.list_digests(dd) == [_sha(LIVE)]
    assert ModelStore(str(dd)).get("m_same").artifact_digests[WEIGHTS] == _sha(LIVE)


def test_import_never_touches_live_weights_file(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    _run_task(monkeypatch, dd, {"task": "import_native",
                                "models": [_nn_model("m_x").to_json()],
                                "artifacts": _bundle(OTHER)})
    assert (dd / WEIGHTS).read_bytes() == LIVE, "线上权重文件被导入改动了"


def test_overwrite_artifacts_switch_is_gone(tmp_path, monkeypatch):
    '`overwrite_artifacts` 必须**已删除**: 内容寻址之后没有任何东西需要被覆盖,'
    import inspect

    from app.api import remote
    src = inspect.getsource(remote)

    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "_q(\"overwrite_artifacts\"" not in code and "overwrite_artifacts=" not in code
    assert "overwrite" not in inspect.signature(ma.plan_restore).parameters
    assert "overwrite" not in inspect.signature(ma.restore).parameters


def test_http_import_restores_artifacts(tmp_path):
    """遗留 #91: `/api/models/import` 此前**静默丢弃** artifacts, 导进来是跑不起来的
    空壳且无提示。内容寻址后它写的是新文件, 可以安全还原了。"""
    from app.api.models import import_models
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(dd))))))

    r = import_models(req, {"models": [_nn_model("m_http").to_json()],
                            "artifacts": _bundle(OTHER)})

    assert r["imported"] == 1
    assert r["artifacts"]["written"] == [WEIGHTS], r
    assert st.get("m_http").artifact_digests[WEIGHTS] == _sha(OTHER)
    assert (dd / WEIGHTS).read_bytes() == LIVE, "HTTP 导入也不许碰线上文件"


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    import sys
    from types import SimpleNamespace
    monkeypatch.setenv("QT_PRIVATE_MODELS_PACKAGE", "fixture_provider")
    monkeypatch.setitem(sys.modules, "fixture_provider.artifacts", SimpleNamespace(
        validate_gate=lambda payload: payload.get("checks", {}).get("count", 0) > 0))


def _gate(raw: bytes, **over) -> dict:

    return {"artifact": WEIGHTS, "sha256": _sha(raw), "verdict": "PASS",
            "checks": {"count": 2},
            **over}


def _push_vault(tmp_path, monkeypatch, dd, raw: bytes, gate: dict | str | None = "auto",
                body: dict | None = None) -> dict:
    """gate: "auto"=配一份合法闸门; dict=按给定内容写; str=原样写(测坏JSON); None=不写。"""
    inc = dd / "vault_incoming"
    (inc / "news").mkdir(parents=True, exist_ok=True)
    (inc / "ai_analysis").mkdir(parents=True, exist_ok=True)
    (inc / "ai_analysis" / WEIGHTS).write_bytes(raw)
    gpath = inc / "ai_analysis" / "bar_nn_weights.gate.json"
    if gpath.exists():
        gpath.unlink()
    if gate == "auto":
        gate = _gate(raw)
    if isinstance(gate, dict):
        gpath.write_text(json.dumps(gate), encoding="utf-8")
    elif isinstance(gate, str):
        gpath.write_text(gate, encoding="utf-8")
    return _run_task(monkeypatch, dd, {"task": "merge_vault", **(body or {})})


def test_vault_push_same_weights_twice_is_noop(tmp_path, monkeypatch):
    """重复推同一份权重不该造模型 —— 幂等靠内容哈希, 不靠 mtime。"""
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    parent = _nn_model("m_parent", name="演示组合", status="running")
    parent.artifact_digests = {WEIGHTS: artifact_store.put(dd, LIVE)}
    st.save(parent)

    r1 = _push_vault(tmp_path, monkeypatch, dd, LIVE)
    r2 = _push_vault(tmp_path, monkeypatch, dd, LIVE)

    assert len(st.list()) == 1, f"幂等推送造出了模型: {[m.id for m in st.list()]}"
    for r in (r1, r2):
        assert r["merged"].get("bar_nn_weights") in ("unchanged", "已有相同权重"), r


def test_vault_push_new_weights_creates_unlisted_child(tmp_path, monkeypatch):
    """重训推送 = 新模型与原模型共存; 原模型一个字节不变; 新模型**绝不自动上架**。"""
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    parent = _nn_model("m_parent", name="演示组合", status="running")
    parent.artifact_digests = {WEIGHTS: artifact_store.put(dd, LIVE)}
    parent.metrics.sharpe = 1.23
    parent.backtest_curve = [{"date": "2026-01-05", "equity": 1.0}]
    parent.listed = True
    st.save(parent)

    r = _push_vault(tmp_path, monkeypatch, dd, OTHER)

    kids = [m for m in st.list() if m.id != "m_parent"]
    assert len(kids) == 1, f"应恰好派生一个新模型: {r}"
    kid = kids[0]
    assert kid.artifact_digests[WEIGHTS] == _sha(OTHER)
    assert kid.listed is False and kid.status != "active", "重训产物绝不自动上架"
    assert kid.lineage.get("parent_id") == "m_parent"
    assert kid.genome.params == parent.genome.params, "同架构, 应继承 genome/params"
    assert kid.initial_capital == parent.initial_capital

    assert kid.metrics.sharpe == 0.0 and not kid.backtest_curve

    p2 = st.get("m_parent")
    assert p2.artifact_digests[WEIGHTS] == _sha(LIVE)
    assert p2.metrics.sharpe == 1.23 and p2.listed is True
    assert artifact_store.read(dd, _sha(LIVE)) == LIVE


    _push_vault(tmp_path, monkeypatch, dd, OTHER)
    assert len([m for m in st.list() if m.id != "m_parent"]) == 1


def test_vault_push_does_not_write_legacy_file(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    parent = _nn_model("m_parent", status="running")
    parent.artifact_digests = {WEIGHTS: artifact_store.put(dd, LIVE)}
    st.save(parent)

    _push_vault(tmp_path, monkeypatch, dd, OTHER)

    assert (dd / WEIGHTS).read_bytes() == LIVE
    assert artifact_store.exists(dd, _sha(OTHER))


def test_vault_push_derives_one_child_per_capital_tier(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    sha = artifact_store.put(dd, LIVE)
    for mid, cap in (("m_30w", 300_000.0), ("m_3w", 30_000.0)):
        m = _nn_model(mid, status="running")
        m.initial_capital = cap
        m.artifact_digests = {WEIGHTS: sha}
        st.save(m)

    _push_vault(tmp_path, monkeypatch, dd, OTHER)

    kids = [m for m in st.list() if m.id not in ("m_30w", "m_3w")]
    assert sorted(k.lineage["parent_id"] for k in kids) == ["m_30w", "m_3w"]


def _parent_with_live(dd, st):
    p = _nn_model("m_parent", name="演示组合", status="running")
    p.artifact_digests = {WEIGHTS: artifact_store.put(dd, LIVE)}
    st.save(p)
    return p


@pytest.mark.parametrize("gate,why", [
    (None, "没有闸门文件"),
    ("not json at all", "闸门文件坏"),
    ({"sha256": "0" * 64, "verdict": "PASS",
      "checks": {"count": 2}}, "sha 指向别的内容"),
    ({"verdict": "PASS", "checks": {"count": 2}}, "闸门没写 sha"),
    ("FAIL_VERDICT", "判定 FAIL"),
    ("SELF_CONTRADICTORY", "verdict=PASS 但检查数量≤0"),
    ("MEAN_MISSING", "verdict=PASS 但没有检查结果"),
])
def test_vault_push_rejected_without_valid_gate(tmp_path, monkeypatch, gate, why):
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    _parent_with_live(dd, st)
    if gate == "FAIL_VERDICT":
        gate = _gate(OTHER, verdict="FAIL",
                     checks={"count": 0})
    elif gate == "SELF_CONTRADICTORY":
        gate = _gate(OTHER, checks={"other": 0, "count": 0})
    elif gate == "MEAN_MISSING":
        gate = _gate(OTHER, checks={"other": 0})

    r = _push_vault(tmp_path, monkeypatch, dd, OTHER, gate=gate)

    assert r["merged"]["bar_nn_weights"].startswith("rejected:"), f"{why}: {r}"
    assert r["merged"].get("bar_nn_gate"), "必须说明拒绝原因(状态接口只说实话)"
    assert not artifact_store.exists(dd, _sha(OTHER)), f"{why}: 拒绝了却把产物落了库"
    assert [m.id for m in st.list()] == ["m_parent"], f"{why}: 拒绝了却派生了模型"
    assert st.get("m_parent").artifact_digests[WEIGHTS] == _sha(LIVE)


def test_vault_push_with_pass_gate_absorbs_and_records_provenance(tmp_path, monkeypatch):
    """过闸的正常路径: 行为与加闸前一致, 且闸门结论**写进谱系**(事后查得到凭什么放行)。"""
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    _parent_with_live(dd, st)

    r = _push_vault(tmp_path, monkeypatch, dd, OTHER)

    assert r["merged"]["bar_nn_weights"] == f"new:{_sha(OTHER)[:12]}"
    kid = next(m for m in st.list() if m.id != "m_parent")
    g = kid.lineage["weight_gate"]
    assert g["verdict"] == "PASS"
    assert g["sha256"] == _sha(OTHER)
    assert kid.listed is False, "过闸也只是允许吸收, 依旧不自动上架"


def test_override_needs_explicit_reason_and_leaves_a_trace(tmp_path, monkeypatch):
    """绕过闸门必须显式给理由; 空字符串不算, 且放行也要在谱系里留痕。"""
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    _parent_with_live(dd, st)

    r0 = _push_vault(tmp_path, monkeypatch, dd, OTHER, gate=None,
                     body={"gate_override_reason": "   "})
    assert r0["merged"]["bar_nn_weights"].startswith("rejected:"), "空理由不该绕过闸门"
    assert not artifact_store.exists(dd, _sha(OTHER))

    r = _push_vault(tmp_path, monkeypatch, dd, OTHER, gate=None,
                    body={"gate_override_reason": "离线夹具复核"})

    assert r["merged"]["bar_nn_weights"] == f"new:{_sha(OTHER)[:12]}"
    kid = next(m for m in st.list() if m.id != "m_parent")
    g = kid.lineage["weight_gate"]
    assert g["verdict"] == "OVERRIDDEN"
    assert "离线夹具复核" in g["override_reason"]
    assert "OVERRIDDEN" in kid.note


def test_gate_not_required_for_idempotent_repush(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    p = _nn_model("m_parent", status="running")
    p.artifact_digests = {WEIGHTS: artifact_store.put(dd, LIVE)}
    st.save(p)

    r = _push_vault(tmp_path, monkeypatch, dd, LIVE, gate=None)

    assert r["merged"]["bar_nn_weights"] == "unchanged"


def test_migrate_dry_run_writes_nothing(tmp_path, monkeypatch):

    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    st.save(_nn_model("m_old", status="running"))

    r = _run_task(monkeypatch, dd, {"task": "migrate_artifacts_cas", "dry_run": True})

    assert r["dry_run"] is True
    assert r["digest"] == _sha(LIVE)
    assert [x["model_id"] for x in r["models"]] == ["m_old"]
    assert not artifact_store.list_digests(dd), "dry_run 却落了盘"
    assert ModelStore(str(dd)).get("m_old").artifact_digests == {}


def test_migrate_backfills_digest_and_ema_bucket(tmp_path, monkeypatch):
    '落库: 权重进库 + 存量模型回填 digest + **EMA 桶按 digest 搬迁**'
    dd = _dd(tmp_path)
    st = ModelStore(str(dd))
    st.save(_nn_model("m_old", status="running"))
    bdir = dd / "barnn"
    bdir.mkdir(exist_ok=True)
    (bdir / "ema_state.json").write_text(json.dumps(
        {"ema": {"SH.600000": 1.5}, "holds": {"m_old": {"SH.600000": 10.0}},
         "last_day": "2026-08-01", "ema_day": "2026-08-01"}), encoding="utf-8")

    r = _run_task(monkeypatch, dd, {"task": "migrate_artifacts_cas"})

    sha = _sha(LIVE)
    assert r["dry_run"] is False and r["digest"] == sha
    assert artifact_store.read(dd, sha) == LIVE
    assert ModelStore(str(dd)).get("m_old").artifact_digests == {WEIGHTS: sha}
    state = json.loads((bdir / "ema_state.json").read_text(encoding="utf-8"))
    assert state["ema_by_digest"][sha] == {"SH.600000": 1.5}
    assert state["holds"] == {"m_old": {"SH.600000": 10.0}}


def test_migrate_is_idempotent(tmp_path, monkeypatch):
    dd = _dd(tmp_path)
    ModelStore(str(dd)).save(_nn_model("m_old", status="running"))
    _run_task(monkeypatch, dd, {"task": "migrate_artifacts_cas"})
    r2 = _run_task(monkeypatch, dd, {"task": "migrate_artifacts_cas"})
    assert r2["models"] == [] and r2["digest"] == _sha(LIVE)


@pytest.mark.parametrize("bad", ["../../auth.json", "abc", "0" * 63, "A" * 64, 123])
def test_store_save_rejects_bogus_digest(tmp_path, bad):

    st = ModelStore(str(tmp_path))
    m = _nn_model("m_bad")
    m.artifact_digests = {WEIGHTS: bad}
    with pytest.raises(ValueError):
        st.save(m)


def test_store_save_accepts_valid_digest_roundtrip(tmp_path):
    st = ModelStore(str(tmp_path))
    m = _nn_model("m_ok")
    m.artifact_digests = {WEIGHTS: _sha(LIVE)}
    st.save(m)
    assert st.get("m_ok").artifact_digests == {WEIGHTS: _sha(LIVE)}
