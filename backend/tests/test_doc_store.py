import json
import threading

import pytest

from app.services import control_store, doc_store, paper_account
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    control_store.reset_connections_for_tests()


    monkeypatch.setattr(control_store, "_enabled", {})
    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    yield
    control_store.reset_connections_for_tests()


def test_default_backend_is_json(monkeypatch):
    '默认必须是 json'
    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    assert doc_store.backend() == "json"


def test_json_backend_still_writes_file(tmp_path):
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    acc.buy("600000", 10.0, 100, as_of=None)
    assert (tmp_path / "paper" / "a1.json").exists()


def test_sqlite_backend_writes_db_not_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    acc.buy("600000", 10.0, 100, as_of=None)
    assert not (tmp_path / "paper" / "a1.json").exists()
    payload, rev = doc_store.sqlite_load(tmp_path, "paper_account", "a1")
    assert payload["positions"]["600000"]["qty"] == 100
    assert rev >= 1


def test_two_backends_produce_identical_ledger(tmp_path, monkeypatch):
    """**核心对拍**: 同一串操作, json 与 sqlite 两个后端的终态逐字相同。"""
    ops = [("600000", 10.0, 200), ("000001", 20.0, 100), ("600000", 11.0, 100)]

    monkeypatch.delenv("DOC_STORE_BACKEND", raising=False)
    a = PaperAccount(tmp_path / "j", initial_cash=100000.0, account_id="x")
    for code, px, qty in ops:
        a.buy(code, px, qty, as_of=None)
    json_state = json.loads(json.dumps(a.state, sort_keys=True))

    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    b = PaperAccount(tmp_path / "s", initial_cash=100000.0, account_id="x")
    for code, px, qty in ops:
        b.buy(code, px, qty, as_of=None)
    sql_state = json.loads(json.dumps(b.state, sort_keys=True))


    assert json_state["cash"] == sql_state["cash"]
    assert json_state["positions"] == sql_state["positions"]
    assert len(json_state["trades"]) == len(sql_state["trades"])


def test_reload_sees_persisted_state(tmp_path, monkeypatch):
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    a = PaperAccount(tmp_path, initial_cash=50000.0, account_id="a1")
    a.buy("600000", 10.0, 100, as_of=None)
    cash_after = a.state["cash"]

    b = PaperAccount(tmp_path, initial_cash=50000.0, account_id="a1")
    assert b.state["cash"] == cash_after
    assert b.state["positions"]["600000"]["qty"] == 100


def test_sqlite_delete_removes_doc(tmp_path):
    doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 1}, 0)
    assert doc_store.sqlite_delete(tmp_path, "ns", "k") is True
    payload, rev = doc_store.sqlite_load(tmp_path, "ns", "k")
    assert payload is None and rev == 0

    assert doc_store.sqlite_delete(tmp_path, "ns", "k") is False


def test_sqlite_delete_only_hits_the_named_key(tmp_path):
    """删除必须按 (ns, key) 精确命中 —— 误删邻居账户就是把别人的钱删了。"""
    doc_store.sqlite_save(tmp_path, "paper_account", "keep", {"v": 1}, 0)
    doc_store.sqlite_save(tmp_path, "paper_account", "drop", {"v": 2}, 0)
    doc_store.sqlite_save(tmp_path, "quant_model", "drop", {"v": 3}, 0)
    doc_store.sqlite_delete(tmp_path, "paper_account", "drop")
    assert doc_store.sqlite_keys(tmp_path, "paper_account") == ["keep"]
    assert doc_store.sqlite_keys(tmp_path, "quant_model") == ["drop"]


def test_sqlite_delete_fails_closed_when_db_unavailable(tmp_path, monkeypatch):
    """库不可用时删除必须抛错, **绝不静默当成删掉了** —— 那会让调用方在旧世代
    的现金/持仓上继续开新世代(与 sqlite_load 的 fail-closed 同一条纪律)。"""
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    with pytest.raises(OSError):
        doc_store.sqlite_delete(tmp_path, "paper_account", "a1")


def test_sqlite_exists_reports_truth(tmp_path, monkeypatch):
    assert doc_store.sqlite_exists(tmp_path, "paper_account", "a1") is False
    doc_store.sqlite_save(tmp_path, "paper_account", "a1", {"cash": 1.0}, 0)
    assert doc_store.sqlite_exists(tmp_path, "paper_account", "a1") is True
    doc_store.sqlite_delete(tmp_path, "paper_account", "a1")
    assert doc_store.sqlite_exists(tmp_path, "paper_account", "a1") is False
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    with pytest.raises(OSError):
        doc_store.sqlite_exists(tmp_path, "paper_account", "a1")


@pytest.mark.parametrize("be", ["json", "sqlite"])
@pytest.mark.parametrize("wipe", ["purge", "destroy"])
def test_wipe_clears_ledger_in_both_backends(tmp_path, monkeypatch, be, wipe):
    '买入 → purge()/destroy() → 重开账户: 现金/持仓必须回到初始'
    monkeypatch.setenv("DOC_STORE_BACKEND", be)
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    assert acc.buy("600000", 10.0, 100, as_of=None)["status"] == "ok"
    assert acc.state["cash"] < 100000.0 and acc.state["positions"]

    getattr(acc, wipe)()

    fresh = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    assert fresh.state["cash"] == 100000.0, f"{be} 后端 {wipe}() 后现金仍是上一世代的"
    assert fresh.state["positions"] == {}, f"{be} 后端 {wipe}() 后持仓仍在"


def test_reuse_after_purge_can_still_write(tmp_path, monkeypatch):
    'purge() 之后**同一个实例**直接 `_save()` 必须还能写进去'
    monkeypatch.setenv("DOC_STORE_BACKEND", "sqlite")
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    acc.buy("600000", 10.0, 100, as_of=None)
    acc.purge()

    acc.state = {"cash": 100000.0, "initial_cash": 100000.0, "positions": {}, "trades": []}
    acc._save()

    payload, _rev = doc_store.sqlite_load(tmp_path, "paper_account", "a1")
    assert payload is not None and payload["cash"] == 100000.0


@pytest.mark.parametrize("be", ["json", "sqlite"])
def test_account_exists_matches_the_active_backend(tmp_path, monkeypatch, be):
    """账户存在性必须问存储接口, 不能问 JSON 文件路径(sqlite 下它恒不存在)。"""
    monkeypatch.setenv("DOC_STORE_BACKEND", be)
    assert paper_account.account_exists(tmp_path, "a1") is False
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="a1")
    acc.buy("600000", 10.0, 100, as_of=None)
    assert paper_account.account_exists(tmp_path, "a1") is True
    acc.purge()
    assert paper_account.account_exists(tmp_path, "a1") is False


def _listed_model(mid: str, cap: float):
    from app.services.quant_models import Genome, QuantModel
    return QuantModel(id=mid, name=f"测试{mid}", source="evolution",
                      genome=Genome(strategy_id="s"), initial_capital=cap, listed=True)


@pytest.mark.parametrize("be", ["json", "sqlite"])
def test_refollow_same_model_keeps_account_in_both_backends(tmp_path, monkeypatch, be):
    """重复跟随同一模型必须早退(账户在累积盈利, 重复点击不应重新建仓)。"""
    from app.services.model_runner import follow_model
    monkeypatch.setenv("DOC_STORE_BACKEND", be)
    m = _listed_model("mkeep", 30000.0)
    r1 = follow_model(str(tmp_path), "hank", m, last_prices={})
    acc_id = r1["account_id"]
    cash_before = PaperAccount(tmp_path, account_id=acc_id).state["cash"]

    r2 = follow_model(str(tmp_path), "hank", m, last_prices={})
    assert r2.get("message") == "已在跟踪该模型", f"{be} 后端下没认出账户已存在"
    assert PaperAccount(tmp_path, account_id=acc_id).state["cash"] == cash_before


@pytest.mark.parametrize("be", ["json", "sqlite"])
def test_switch_model_and_back_starts_a_clean_generation(tmp_path, monkeypatch, be):
    """跟随A → 自己买票 → 换到B → 再换回A: account_id 与第一次完全相同,
    新世代必须从模型初始资金起步, 不得带入上一世代的现金/持仓(资金状态污染)。"""
    from app.services.model_runner import follow_model
    monkeypatch.setenv("DOC_STORE_BACKEND", be)
    m_a, m_b = _listed_model("mgenA", 30000.0), _listed_model("mgenB", 50000.0)

    r1 = follow_model(str(tmp_path), "walt", m_a, last_prices={})
    acc_id = r1["account_id"]
    uacc = PaperAccount(tmp_path, account_id=acc_id, admission=False)
    assert uacc.buy("600000", 10.0, 500, as_of=None)["status"] == "ok"

    follow_model(str(tmp_path), "walt", m_b, last_prices={})
    r3 = follow_model(str(tmp_path), "walt", m_a, last_prices={})
    assert r3["account_id"] == acc_id

    gen2 = PaperAccount(tmp_path, account_id=acc_id)
    assert gen2.state["cash"] == 30000.0, f"{be} 后端: 新世代带着上一世代的现金"
    assert gen2.state["positions"] == {}, f"{be} 后端: 新世代带着上一世代的持仓"
    assert gen2.state["trades"] == [], f"{be} 后端: 新世代带着上一世代的成交流水"


def test_rev_conflict_refuses_to_overwrite(tmp_path):
    doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 1}, 0)
    _payload, rev = doc_store.sqlite_load(tmp_path, "ns", "k")
    doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 2}, rev)
    with pytest.raises(doc_store.DocConflict):
        doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 3}, rev)
    got, _ = doc_store.sqlite_load(tmp_path, "ns", "k")
    assert got["v"] == 2, "冲突时不得覆盖别人的写"


def test_concurrent_writes_lose_nothing(tmp_path):
    """40 线程各写一个 key —— 复刻 preferences 的丢更新变异实验, 丢失必须为 0。"""
    errs = []

    def w(i: int):
        try:
            doc_store.sqlite_save(tmp_path, "ns", f"k{i}", {"i": i}, 0)
        except Exception as e:
            errs.append(e)

    ts = [threading.Thread(target=w, args=(i,)) for i in range(40)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, f"并发写异常: {errs[:3]}"
    assert len(doc_store.sqlite_keys(tmp_path, "ns")) == 40


def test_fail_closed_when_db_unavailable(tmp_path, monkeypatch):
    """库不可用时读必须抛错, **绝不返回默认值** —— 那等于凭空印钱。"""
    monkeypatch.setattr(control_store, "_enabled",
                        {control_store._cache_key(tmp_path): False})
    with pytest.raises(OSError):
        doc_store.sqlite_load(tmp_path, "paper_account", "a1")


def test_migrate_is_idempotent_and_verifiable(tmp_path):
    src = tmp_path / "paper"
    src.mkdir(parents=True)
    for i in range(3):
        (src / f"acc{i}.json").write_text(
            json.dumps({"cash": 1000.0 * i, "positions": {}, "trades": []}),
            encoding="utf-8")

    r1 = doc_store.migrate_dir(tmp_path, "paper_account", src)
    assert r1["migrated"] == 3 and not r1["failed"]
    r2 = doc_store.migrate_dir(tmp_path, "paper_account", src)
    assert r2["migrated"] == 0 and r2["skipped_existing"] == 3

    v = doc_store.verify_dir(tmp_path, "paper_account", src)
    assert v["equal"] == 3 and not v["mismatch"] and not v["missing"]


def test_verify_reports_mismatch_honestly(tmp_path):
    src = tmp_path / "paper"
    src.mkdir(parents=True)
    (src / "a.json").write_text(json.dumps({"cash": 1.0}), encoding="utf-8")
    doc_store.migrate_dir(tmp_path, "paper_account", src)
    (src / "a.json").write_text(json.dumps({"cash": 999.0}), encoding="utf-8")
    v = doc_store.verify_dir(tmp_path, "paper_account", src)
    assert v["mismatch"] == ["a"], "对拍必须如实报不等, 不许自动修平"


def test_migrate_keeps_source_by_default(tmp_path):
    src = tmp_path / "paper"
    src.mkdir(parents=True)
    (src / "a.json").write_text(json.dumps({"cash": 1.0}), encoding="utf-8")
    doc_store.migrate_dir(tmp_path, "paper_account", src)
    assert (src / "a.json").exists(), "默认不得动源文件(回滚要靠它)"


def test_mutation_without_rev_guard_loses_update(tmp_path):
    """变异: 写入不带 rev 条件 → 后写覆盖先写(丢更新), 证明乐观锁不是摆设。"""
    from app.services.control_store import _lock
    doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 1}, 0)
    _p, rev = doc_store.sqlite_load(tmp_path, "ns", "k")
    doc_store.sqlite_save(tmp_path, "ns", "k", {"v": 2}, rev)

    c = doc_store._conn(tmp_path)
    with _lock:
        c.execute("UPDATE json_docs SET payload=? WHERE ns='ns' AND key='k'",
                  (json.dumps({"v": 3}),))
        c.commit()
    got, _ = doc_store.sqlite_load(tmp_path, "ns", "k")
    assert got["v"] == 3, "变异版本没覆盖成功, 说明本用例没测到点子上"
