from __future__ import annotations

import json
import logging
import types
from datetime import date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import trade_calendar
from app.services.quant_models import (
    Genome,
    ModelMetrics,
    ModelStore,
    QuantModel,
    in_trading_state,
    is_model_trading,
    is_pending_start,
    listable_error,
)

_KEY = "test-remote-key"
DIGEST = "ab" * 32


def _freeze(monkeypatch, d: date):
    monkeypatch.setattr(trade_calendar, "cn_now",
                        lambda: datetime(d.year, d.month, d.day, 10, 0,
                                         tzinfo=trade_calendar._CN_TZ))


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    _freeze(monkeypatch, date(2026, 11, 17))


def _ext(mid="m_src", *, status="running", listed=False, start_date="", **kw) -> QuantModel:
    return QuantModel(
        id=mid, name="30万组合", source="nn",
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance", "in_rank": 4, "out_rank": 11},
                      holding_days=1, max_positions=30),
        metrics=ModelMetrics(sharpe=2.5, total_return=0.4, n_trades=120, dsr=0.9,
                             dsr_evaluated=True),
        window={"start": "2025-01-01", "end": "2026-10-31"},
        backtest_curve=[{"date": "2026-01-02", "equity": 1.0},
                        {"date": "2026-06-01", "equity": 1.3}],
        initial_capital=300_000.0, status=status, listed=listed, start_date=start_date,
        lineage={"parent_id": "m_old", "trained_at": "2026-10-01"},
        artifact_digests={"bar_nn_weights.npz": DIGEST}, **kw)


def _daily(mid="m_daily", **kw) -> QuantModel:
    return QuantModel(id=mid, name="日线", source="seed",
                      genome=Genome(strategy_id="example_ma_golden_cross"), **kw)


def _intraday(mid="m_intra", **kw) -> QuantModel:
    return QuantModel(id=mid, name="盘中", source="seed",
                      genome=Genome(strategy_id="intraday_news"), **kw)


def test_repro_pending_external_model_not_trading_before_start(monkeypatch):
    """改前: is_model_trading 只看交易态+上架闸, 带未来 start_date 的模型照样算交易中。"""
    m = _ext(start_date="2026-11-18")
    assert in_trading_state(m) and not listable_error(m)
    assert is_model_trading(m) is False, "开始交易日之前不许交易"
    _freeze(monkeypatch, date(2026, 11, 18))
    assert is_model_trading(m) is True, "开始交易日当天交易"
    _freeze(monkeypatch, date(2026, 11, 25))
    assert is_model_trading(m) is True, "开始交易日之后交易"


_KINDS = {"ext": _ext, "daily": _daily, "intra": _intraday}


@pytest.mark.parametrize("kind", sorted(_KINDS))
@pytest.mark.parametrize("status", ["candidate", "running", "active", "archived"])
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("sd", ["", "2026-11-17", "2026-11-16", "2020-01-01"])
def test_empty_or_past_start_date_behaves_exactly_like_legacy(kind, status, listed, sd):
    """空/已到 start_date: is_model_trading 与改前公式(交易态 and 过上架闸)逐个相同。"""
    m = _KINDS[kind](status=status, listed=listed, start_date=sd)
    assert is_model_trading(m) == (in_trading_state(m) and not listable_error(m))


@pytest.mark.parametrize("sd,today,pending", [
    ("2026-11-17", date(2026, 11, 17), False),
    ("2026-11-18", date(2026, 11, 17), True),
    ("2026-11-16", date(2026, 11, 17), False),
    ("", date(2026, 11, 17), False),
    ("  ", date(2026, 11, 17), False),
    ("2026/11/18", date(2026, 11, 17), True),
    ("20261118", date(2026, 11, 17), True),
    ("2026-13-40", date(2026, 11, 17), True),
    ("abc", date(2026, 11, 17), True),
])
def test_is_pending_start_boundaries(sd, today, pending):
    assert is_pending_start(_ext(start_date=sd), today=today) is pending


def test_is_pending_start_default_today_uses_cn_now(monkeypatch):
    m = _ext(start_date="2026-11-18")
    assert is_pending_start(m) is True
    _freeze(monkeypatch, date(2026, 11, 18))
    assert is_pending_start(m) is False


def test_start_date_not_in_listable_error():
    """不进上架闸: 否则上架/降级/自动转正会把待开始模型误降级。"""
    assert listable_error(_ext(start_date="2026-12-01")) == ""


def test_from_json_roundtrip_keeps_start_date(tmp_path):
    m = _ext(start_date="2026-11-23")
    assert QuantModel.from_json(m.to_json()).start_date == "2026-11-23"
    st = ModelStore(tmp_path)
    st.save(m)
    got = st.get("m_src")
    assert got.start_date == "2026-11-23"
    got.note = "改备注再存一次"
    st.save(got)
    assert st.get("m_src").start_date == "2026-11-23", "读出再存一次不得丢 start_date"


def test_legacy_doc_without_start_date_reads_empty():
    d = _ext().to_json()
    d.pop("start_date")
    assert QuantModel.from_json(d).start_date == ""


@pytest.mark.parametrize("bad", ["2026/11/23", "20261123", "2026-02-30", "下周一"])
def test_save_rejects_illegal_start_date(tmp_path, bad):
    with pytest.raises(ValueError, match="开始交易日"):
        ModelStore(tmp_path).save(_ext(start_date=bad))
    assert not (tmp_path / "models" / "m_src.json").exists()


def test_started_model_start_date_immutable(tmp_path):
    st = ModelStore(tmp_path)
    st.save(_ext(start_date="2026-11-16"))
    m = st.get("m_src")
    before = (tmp_path / "models" / "m_src.json").read_text(encoding="utf-8")
    ts = m.updated_at
    m.start_date = "2026-11-20"
    with pytest.raises(ValueError, match="已于 2026-11-16 起跑"):
        st.save(m)
    assert m.updated_at == ts, "被拒的 save 零副作用"
    assert (tmp_path / "models" / "m_src.json").read_text(encoding="utf-8") == before
    m.start_date = ""
    with pytest.raises(ValueError, match="不可再改"):
        st.save(m)


def test_start_day_itself_counts_as_started(tmp_path):
    st = ModelStore(tmp_path)
    st.save(_ext(start_date="2026-11-17"))
    m = st.get("m_src")
    m.start_date = "2026-11-18"
    with pytest.raises(ValueError, match="不可再改"):
        st.save(m)


def test_not_yet_started_start_date_can_change(tmp_path):
    st = ModelStore(tmp_path)
    st.save(_ext(start_date="2026-11-20"))
    m = st.get("m_src")
    m.start_date = "2026-11-23"
    st.save(m)
    assert st.get("m_src").start_date == "2026-11-23"


def test_trading_model_without_start_date_cannot_get_one(tmp_path):
    """空 = 立即交易; 已在交易态的老模型补设未来日期会带着持仓停摆, 拒绝。候选模型可以设。"""
    st = ModelStore(tmp_path)
    st.save(_ext("m_run", status="running"))
    st.save(_ext("m_cand", status="candidate"))
    run = st.get("m_run")
    run.start_date = "2026-11-23"
    with pytest.raises(ValueError, match="不可再补设"):
        st.save(run)
    cand = st.get("m_cand")
    cand.start_date = "2026-11-23"
    st.save(cand)
    assert st.get("m_cand").start_date == "2026-11-23"


def test_sqlite_backend_roundtrip_and_immutable(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    st = ModelStore(tmp_path)
    st.save(_ext(start_date="2026-11-20"))
    m = st.get("m_src")
    assert m.start_date == "2026-11-20"
    m.start_date = "2026-11-23"
    st.save(m)
    _freeze(monkeypatch, date(2026, 11, 23))
    m = st.get("m_src")
    m.start_date = "2026-11-24"
    with pytest.raises(ValueError, match="不可再改"):
        st.save(m)
    assert st.get("m_src").start_date == "2026-11-23"


def test_ops_audit_watches_start_date_without_legacy_noise(tmp_path, monkeypatch):
    from app.services import ops_audit
    from app.services.quant_models import _OPS_AUDIT_WATCH_FIELDS
    assert "start_date" in _OPS_AUDIT_WATCH_FIELDS
    recs = []
    monkeypatch.setattr(ops_audit, "record", lambda dd, **kw: recs.append(kw))

    legacy = _ext(status="candidate").to_json()
    legacy.pop("start_date")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "m_src.json").write_text(json.dumps(legacy), encoding="utf-8")
    st = ModelStore(tmp_path)
    m = st.get("m_src")
    m.note = "x"
    st.save(m)
    assert recs == [], recs
    m = st.get("m_src")
    m.start_date = "2026-11-23"
    st.save(m)
    assert recs and recs[-1]["detail"]["changes"] == {"start_date": ["", "2026-11-23"]}


def _run_all(tmp_path, monkeypatch, st):
    from app.services import model_runner, price_lookup
    ran = []
    monkeypatch.setattr(price_lookup, "fetch_run_prices", lambda fn, codes, dd: ({}, {}))
    monkeypatch.setattr(model_runner, "run_model_daily",
                        lambda m, **kw: ran.append(m.id) or {"model_id": m.id})
    res = model_runner.run_all_listed(data_dir=tmp_path, store=st, strategy_engine=None,
                                      last_prices_fn=lambda codes: {})
    return res, ran


def test_run_all_listed_skips_pending_without_gated_warning(tmp_path, monkeypatch, caplog):
    st = ModelStore(tmp_path)
    st.save(_ext("m_pend", start_date="2026-11-23"))
    st.save(_ext("m_live"))
    st.save(_daily("m_bad", status="running"))
    with caplog.at_level(logging.INFO, logger="app.services.model_runner"):
        res, ran = _run_all(tmp_path, monkeypatch, st)
    assert ran == ["m_live"]
    assert res["ran"] == 1
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("m_bad" in w for w in warns), "上架闸拦下的照旧 WARNING"
    assert not any("m_pend" in w for w in warns), "待开始不是被闸拦下, 不许刷 WARNING"
    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("待开始 1 个" in i and "m_pend=2026-11-23" in i for i in infos)


def test_run_all_listed_gated_return_unchanged_and_excludes_pending(tmp_path, monkeypatch):
    st = ModelStore(tmp_path)
    st.save(_ext("m_pend", start_date="2026-11-23"))
    st.save(_daily("m_bad", status="running"))
    res, ran = _run_all(tmp_path, monkeypatch, st)
    assert ran == [] and res["ran"] == 0
    assert res["gated"] == ["m_bad"]


def test_bar_nn_scoring_does_not_select_pending_model(tmp_path, monkeypatch):
    from app.services import bar_nn_server
    st = ModelStore(tmp_path)
    st.save(_ext("m_pend", start_date="2026-11-18"))
    assert bar_nn_server.run_daily_scoring(tmp_path, st)["status"] == "no_models"
    _freeze(monkeypatch, date(2026, 11, 18))

    assert bar_nn_server.run_daily_scoring(tmp_path, st)["status"] != "no_models"


def _src_store(tmp_path):
    from app.services import artifact_store
    from app.services.paper_account import PaperAccount
    sha = artifact_store.put(tmp_path, b"fake-weights")
    st = ModelStore(tmp_path)
    m = _ext()
    m.artifact_digests = {"bar_nn_weights.npz": sha}
    st.save(m)
    acc = PaperAccount(tmp_path, initial_cash=300_000.0, account_id="model_m_src")
    acc.state.setdefault("positions", {})["600000"] = {"qty": 100, "cost": 10.0}
    acc._save()
    return st


def test_duplicate_fields(tmp_path):
    from app.services import artifact_store
    from app.services.model_duplicate import duplicate_model
    from app.services.paper_account import account_exists
    st = _src_store(tmp_path)
    src_before = (tmp_path / "models" / "m_src.json").read_text(encoding="utf-8")
    arts_before = sorted(p.name for p in artifact_store.dir_for(tmp_path).iterdir())
    kid = duplicate_model(st, "m_src", start_date="2026-11-23")
    got = st.get(kid.id)
    src = st.get("m_src")
    assert got.id != "m_src" and got.id.startswith("m_")
    assert got.name == "30万组合·1123起跑"
    assert (got.status, got.listed, got.bound_to_paper) == ("running", False, False)
    assert got.start_date == got.trial_started_at == "2026-11-23"
    assert got.listed_at == ""
    assert got.initial_capital == 300_000.0
    assert got.lineage == {"parent_id": "m_old", "trained_at": "2026-10-01",
                           "duplicated_from": "m_src"}
    assert got.note == "复制自 m_src 30万组合, 起跑日 2026-11-23"
    assert got.artifact_digests == src.artifact_digests, "权重共用同一 digest"
    assert sorted(p.name for p in artifact_store.dir_for(tmp_path).iterdir()) == arts_before, \
        "不复制权重文件"
    assert got.genome == src.genome and got.genome is not src.genome
    assert got.genome.params is not src.genome.params, "genome 深拷贝"
    assert got.metrics == src.metrics and got.window == src.window
    assert got.backtest_curve == src.backtest_curve
    assert not account_exists(tmp_path, f"model_{kid.id}"), "不复制/不新建账户"
    assert account_exists(tmp_path, "model_m_src")
    assert (tmp_path / "models" / "m_src.json").read_text(encoding="utf-8") == src_before, \
        "不污染原模型"
    assert is_model_trading(got) is False, "开始交易日之前不交易"


def test_duplicate_custom_name(tmp_path):
    from app.services.model_duplicate import duplicate_model
    st = _src_store(tmp_path)
    assert duplicate_model(st, "m_src", start_date="2026-11-24", name=" 周二 ").name == "周二"


@pytest.mark.parametrize("sd,match", [
    ("2026-11-21", "不是交易日"),
    ("2027-01-01", "不是交易日"),
    ("2026-11-17", "严格晚于今天"),
    ("2026-11-16", "严格晚于今天"),
    ("2026/11/23", "YYYY-MM-DD"),
    ("", "必须指定开始交易日"),
    (None, "必须指定开始交易日"),
    (20261123, "YYYY-MM-DD"),
])
def test_duplicate_rejects_bad_start_date(tmp_path, sd, match):
    from app.services.model_duplicate import DuplicateInvalid, duplicate_model
    st = _src_store(tmp_path)
    with pytest.raises(DuplicateInvalid, match=match) as ei:
        duplicate_model(st, "m_src", start_date=sd)
    assert ei.value.http_status == 400
    assert [m.id for m in st.list()] == ["m_src"]


def test_duplicate_missing_source(tmp_path):
    from app.services.model_duplicate import DuplicateNotFound, duplicate_model
    with pytest.raises(DuplicateNotFound) as ei:
        duplicate_model(ModelStore(tmp_path), "m_nope", start_date="2026-11-23")
    assert ei.value.http_status == 404


def test_duplicate_rejects_source_failing_listing_gate(tmp_path):
    from app.services.model_duplicate import DuplicateInvalid, duplicate_model
    st = ModelStore(tmp_path)
    st.save(_daily("m_d"))
    with pytest.raises(DuplicateInvalid, match="不可进入交易态"):
        duplicate_model(st, "m_d", start_date="2026-11-23")


def test_duplicate_id_collision(tmp_path, monkeypatch):
    from app.services import model_duplicate
    st = _src_store(tmp_path)
    st.save(_ext("m_taken", status="candidate"))
    before = (tmp_path / "models" / "m_taken.json").read_text(encoding="utf-8")
    monkeypatch.setattr(model_duplicate, "new_model_id", lambda: "m_taken")
    with pytest.raises(model_duplicate.DuplicateConflict, match="已存在") as ei:
        model_duplicate.duplicate_model(st, "m_src", start_date="2026-11-23")
    assert ei.value.http_status == 409
    assert (tmp_path / "models" / "m_taken.json").read_text(encoding="utf-8") == before, \
        "凭空构造的对象会绕过 CAS 整体覆盖, 必须先确认新 id 不存在"


def test_duplicate_same_start_date_twice_rejected_with_existing_id(tmp_path):
    from app.services.model_duplicate import DuplicateConflict, duplicate_model
    st = _src_store(tmp_path)
    first = duplicate_model(st, "m_src", start_date="2026-11-23")
    with pytest.raises(DuplicateConflict) as ei:
        duplicate_model(st, "m_src", start_date="2026-11-23")
    assert ei.value.existing_id == first.id
    assert ei.value.detail()["existing_id"] == first.id
    assert len(st.list()) == 2


def test_import_roundtrip_keeps_start_date(tmp_path):
    """导出(to_json) → POST /api/models/import → start_date 不丢(走 from_json)。"""
    from app.api import models as models_api
    from app.services.model_duplicate import duplicate_model
    st = _src_store(tmp_path)
    kid = duplicate_model(st, "m_src", start_date="2026-11-25")
    exported = st.get(kid.id).to_json()
    other = tmp_path / "restore"
    other.mkdir()
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=other))
    r = TestClient(app).post("/api/models/import", json={"models": [exported]})
    assert r.status_code == 200 and r.json()["imported"] == 1, r.text
    got = ModelStore(other).get(kid.id)
    assert got.start_date == "2026-11-25"
    assert got.lineage["duplicated_from"] == "m_src"


@pytest.fixture
def http(tmp_path):
    from app.api import models as models_api
    app = FastAPI()
    app.include_router(models_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path))
    _src_store(tmp_path)
    return TestClient(app)


def test_copy_market_holidays_match_store_overrides(http, tmp_path, monkeypatch):
    overrides = {"add_holidays": ["2026-11-23"], "remove_holidays": ["2027-01-01"]}
    monkeypatch.setattr(trade_calendar, "_custom", lambda data_dir: overrides)
    holidays = trade_calendar.market_holidays(tmp_path)
    assert "2026-11-23" in holidays and "2027-01-01" not in holidays
    assert http.post("/api/models/m_src/duplicate", json={"start_dates": ["2026-11-23"]}).status_code == 400


def test_http_duplicate_many(http, tmp_path):
    url = "/api/models/m_src/duplicate"
    days = ["2026-11-23", "2026-11-24"]
    for bad in ([], [days[0], days[0]], [days[0], "2026-11-21"], "2026-11-23"):
        assert http.post(url, json={"start_dates": bad}).status_code == 400
    assert http.post(url, json={"start_dates": days, "start_date": days[0]}).status_code == 400
    r = http.post(url, json={"start_dates": days, "name": "动量"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["created"] == 2
    assert [m["name"] for m in data["copies"]] == ["动量·1123起跑", "动量·1124起跑"]
    store = ModelStore(tmp_path)
    for day, item in zip(days, data["copies"], strict=True):
        kid = store.get(item["id"])
        assert kid.start_date == day and kid.status == "running" and not kid.listed
        assert kid.lineage["duplicated_from"] == "m_src"
    conflict = http.post(url, json={"start_dates": ["2026-11-25", days[1]]})
    assert conflict.status_code == 409 and conflict.json()["detail"]["reason"]
    assert not any(m.start_date == "2026-11-25" for m in store.list())


def test_http_duplicate(http, tmp_path):
    r = http.post("/api/models/m_src/duplicate", json={"start_date": "2026-11-23"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["start_date"] == "2026-11-23" and j["status"] == "running"
    assert j["name"] == "30万组合·1123起跑" and j["duplicated_from"] == "m_src"
    assert ModelStore(tmp_path).get(j["id"]) is not None
    r2 = http.post("/api/models/m_src/duplicate", json={"start_date": "2026-11-23"})
    assert r2.status_code == 409 and r2.json()["detail"]["existing_id"] == j["id"]
    assert http.post("/api/models/m_src/duplicate",
                     json={"start_date": "2026-11-21"}).status_code == 400
    assert http.post("/api/models/m_x/duplicate",
                     json={"start_date": "2026-11-23"}).status_code == 404


@pytest.fixture
def remote(tmp_path, monkeypatch):
    from app.api import remote as remote_api
    monkeypatch.setenv("REMOTE_API_KEY", _KEY)
    app = FastAPI()
    app.include_router(remote_api.router)
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path),
                                           db=None)
    app.state.strategy_engine = None
    client = TestClient(app)

    def post(task, **body):
        return client.post("/api/remote/task", json={"task": task, **body},
                           headers={"X-API-Key": _KEY})
    return post


WEEK = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]


def test_remote_duplicate_model_five_weekdays(remote, tmp_path):
    _src_store(tmp_path)
    r = remote("duplicate_model", model_id="m_src", start_dates=WEEK, name="30万")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] == 5
    assert [c["start_date"] for c in j["copies"]] == WEEK
    assert j["copies"][0]["name"] == "30万·1123起跑"
    st = ModelStore(tmp_path)
    assert len(st.list()) == 6
    assert len({m.artifact_digests["bar_nn_weights.npz"] for m in st.list()}) == 1


@pytest.mark.parametrize("bad", [
    ["2026-11-23", "2026-11-21"],
    ["2026-11-23", "2026-11-17"],
    ["2026-11-23", "bad"],
    ["2026-11-23", "2026-11-23"],
    [],
])
def test_remote_duplicate_all_or_nothing(remote, tmp_path, bad):
    _src_store(tmp_path)
    r = remote("duplicate_model", model_id="m_src", start_dates=bad)
    assert r.status_code == 400, r.text
    assert [m.id for m in ModelStore(tmp_path).list()] == ["m_src"], "一个都不许建"


def test_remote_duplicate_conflict_creates_nothing(remote, tmp_path):
    _src_store(tmp_path)
    assert remote("duplicate_model", model_id="m_src", start_dates=["2026-11-24"]).status_code == 200
    r = remote("duplicate_model", model_id="m_src", start_dates=["2026-11-23", "2026-11-24"])
    assert r.status_code == 409
    assert len(ModelStore(tmp_path).list()) == 2, "11-23 也不许建出来"


def test_remote_duplicate_missing_model_404(remote):
    assert remote("duplicate_model", model_id="m_x", start_dates=WEEK).status_code == 404


def test_remote_export_carries_start_date(remote, tmp_path):
    st = _src_store(tmp_path)
    from app.services.model_duplicate import duplicate_model
    kid = duplicate_model(st, "m_src", start_date="2026-11-26")
    r = remote("export_model", model_id=kid.id)
    assert r.status_code == 200 and r.json()["model"]["start_date"] == "2026-11-26"


@pytest.mark.parametrize("mk", [
    lambda: _ext("m_t", start_date="2026-11-23"),
    lambda: _ext("m_t", status="archived"),
    lambda: _ext("m_t", status="candidate"),
])
def test_submit_target_portfolio_rejects_non_trading(remote, tmp_path, mk):
    ModelStore(tmp_path).save(mk())
    r = remote("submit_target_portfolio", model_id="m_t", targets=[])
    assert r.status_code == 409, r.text
    assert "交易态" in r.json()["detail"]


def test_submit_target_portfolio_normal_model_unchanged(remote, tmp_path):
    ModelStore(tmp_path).save(_ext("m_t"))
    assert remote("submit_target_portfolio", model_id="m_t", targets=[]).status_code == 200
    ModelStore(tmp_path).save(_ext("m_p", start_date="2026-11-17"))
    assert remote("submit_target_portfolio", model_id="m_p", targets=[]).status_code == 200


def test_auto_promote_skips_duplicates(tmp_path, monkeypatch):
    from app.services import model_runner
    from app.services.model_duplicate import duplicate_model
    st = _src_store(tmp_path)
    kid = duplicate_model(st, "m_src", start_date="2026-11-18")
    st.save(_ext("m_plain"))
    for mid in (kid.id, "m_plain"):
        p = model_runner._actions_path(tmp_path, mid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps({"date": d}) + "\n"
                             for d in ("2026-11-18", "2026-11-19", "2026-11-20")),
                     encoding="utf-8")
    _freeze(monkeypatch, date(2026, 11, 20))
    promoted = model_runner.auto_promote_running(st, tmp_path)
    assert promoted == ["m_plain"], promoted
    assert st.get(kid.id).listed is False
    assert st.get("m_plain").listed is True


def test_weight_push_does_not_derive_from_duplicates(tmp_path, monkeypatch):
    from app.api.remote.tasks.data import _absorb_bar_nn_weights
    from app.services.model_duplicate import duplicate_model
    st = _src_store(tmp_path)
    kid = duplicate_model(st, "m_src", start_date="2026-11-18")
    _freeze(monkeypatch, date(2026, 11, 18))
    assert is_model_trading(st.get(kid.id)), "副本已起跑, 是在跑的 NN 模型"
    inc = tmp_path / "vault_incoming" / "ai_analysis"
    inc.mkdir(parents=True)
    (inc / "bar_nn_weights.npz").write_bytes(b"new-weights")
    res = _absorb_bar_nn_weights(tmp_path, st, override_reason="测试")
    parents = sorted(d["parent_id"] for d in res["bar_nn_derived"])
    assert parents == ["m_src"], res


def test_save_ema_state_holds_cap_40(tmp_path):
    from app.services.bar_nn_server import save_ema_state
    ok = {f"m_{i:02d}": {"SZ.000001": 10.0} for i in range(40)}
    save_ema_state(tmp_path, {"ema": {}, "holds": ok})
    bad = {**ok, "m_40": {}}
    with pytest.raises(ValueError, match="≤40档"):
        save_ema_state(tmp_path, {"ema": {}, "holds": bad})


def test_ema_by_digest_cap_still_20(tmp_path):
    from app.services.bar_nn_server import save_ema_state
    with pytest.raises(ValueError, match="ema_by_digest"):
        save_ema_state(tmp_path, {"ema": {}, "holds": {},
                                  "ema_by_digest": {f"d{i}": {} for i in range(21)}})


def test_duplicate_module_is_registered_trading_state_writer_and_gated():
    """副本落 running 是置交易态入口: 必须过 listable_error, 且登记在白名单(按 Linux 路径口径)。"""
    import inspect
    import re

    import app.services.model_duplicate as md
    src = inspect.getsource(md)
    assert "listable_error" in src
    pat = re.compile(r"""\.listed\s*=\s*True|\.status\s*=\s*["']running["']""")
    assert any(pat.search(ln.split("#")[0]) for ln in src.splitlines())
    from pathlib import Path
    psrc = (Path(__file__).parent / "test_evolution_execution_parity.py").read_text(
        encoding="utf-8")
    assert '"services/model_duplicate.py"' in psrc
