from __future__ import annotations

from types import SimpleNamespace

from app.services.quant_models import Genome, ModelStore, QuantModel


def _nn(mid: str, status: str) -> QuantModel:
    return QuantModel(
        id=mid, name=mid, source="nn",
        genome=Genome(strategy_id="bar_nn_portfolio",
                      params={"engine": "external_rebalance",
                              "model_kind": "bar_nn_portfolio"},
                      holding_days=5, max_positions=5),
        initial_capital=30000.0, status=status, listed=False)


def _run(monkeypatch, dd, body: dict):
    """与 test_artifact_cas 同一套调法(绕开鉴权, 假 request 补齐 handler 要的字段)。"""
    from app.api import remote
    monkeypatch.setattr(remote, "_check", lambda *a, **k: None)
    req = SimpleNamespace(
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace(
            repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(dd))),
            strategy_engine=None)))
    return remote.run_task(req, body)


def test_listing_an_archived_model_makes_it_active(tmp_path, monkeypatch):
    dd = tmp_path / "data"
    dd.mkdir()
    st = ModelStore(str(dd))
    st.save(_nn("m_arch", "archived"))

    _run(monkeypatch, dd, {"task": "set_listed", "model_id": "m_arch", "listed": True})

    m = st.get("m_arch")
    assert m.listed is True
    assert m.status == "active", f"上架了却还挂着 {m.status} —— 卡片会显示'归档'"


def test_candidate_and_running_still_work(tmp_path, monkeypatch):
    """既有两种状态的行为一字不变(这次只是把 archived 加进同一名单)。"""
    dd = tmp_path / "data"
    dd.mkdir()
    st = ModelStore(str(dd))
    for mid, status in (("m_c", "candidate"), ("m_r", "running")):
        st.save(_nn(mid, status))
        _run(monkeypatch, dd, {"task": "set_listed", "model_id": mid, "listed": True})
        assert st.get(mid).status == "active"


def test_unlisting_does_not_resurrect_archived(tmp_path, monkeypatch):
    """反向: 下架一个归档模型不该把它变成 candidate/running(它本来就不在跑)。"""
    dd = tmp_path / "data"
    dd.mkdir()
    st = ModelStore(str(dd))
    st.save(_nn("m_a2", "archived"))

    _run(monkeypatch, dd, {"task": "set_listed", "model_id": "m_a2", "listed": False})

    assert st.get("m_a2").status == "archived"


def test_listing_archived_model_creates_paper_account(tmp_path, monkeypatch):
    '账户创建必须**真的发生**(不是同义反复断言)'
    dd = tmp_path / "data"
    dd.mkdir()
    st = ModelStore(str(dd))
    st.save(_nn("m_arch2", "archived"))
    st.get("m_arch2").initial_capital  # noqa: B018 (触发一次读, 无副作用)

    calls = []
    import app.services.paper_account as pa_mod
    real = pa_mod.PaperAccount
    def _spy(*a, **kw):
        calls.append((a, kw))
        return real(*a, **kw)
    monkeypatch.setattr(pa_mod, "PaperAccount", _spy)

    _run(monkeypatch, dd, {"task": "set_listed", "model_id": "m_arch2", "listed": True})

    assert calls, "PaperAccount 从未被构造 —— 上架时账户创建被跳过了"
    _args, kwargs = calls[0]
    assert kwargs.get("account_id") == "model_m_arch2"
    assert kwargs.get("initial_cash") == 30000.0
