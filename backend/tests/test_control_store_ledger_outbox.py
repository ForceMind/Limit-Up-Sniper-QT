import pytest

from app.services import control_store as cs
from app.services.model_runner import record_action, save_follows
from app.services.paper_account import PaperAccount


@pytest.fixture(autouse=True)
def _reset_conn():
    cs.reset_connections_for_tests()
    cs._enabled = {}
    yield
    cs.reset_connections_for_tests()


def test_ledger_outbox_normal_pairing_is_linked(tmp_path):
    """账本与outbox一一对应时: match=True, 无 only_in_ledger/only_in_outbox。"""
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_ok")
    acc.buy("600000", 10.0, 1000, source_action_id="a1")
    acc.mark_available("600000")
    acc.sell("600000", 11.0, 1000, source_action_id="a2")
    record_action(tmp_path, "ok", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                   "price": 10.0, "qty": 1000, "action_id": "a1"})
    record_action(tmp_path, "ok", {"date": "2026-08-26", "side": "SELL", "code": "600000",
                                   "price": 11.0, "qty": 1000, "action_id": "a2"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["ok"]
    assert node["match"] is True
    assert node["ledger"] == 2 and node["outbox"] == 2
    assert "only_in_ledger" not in node and "only_in_outbox" not in node
    assert rep["ledger_outbox_all_linked"] is True


def test_ledger_outbox_missing_outbox_is_detected(tmp_path):
    '账本有、outbox没有(漏写outbox, 跟随投递断链风险)'
    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_miss")
    acc.buy("600000", 10.0, 1000, source_action_id="m1")
    acc.buy("000001", 12.0, 500, source_action_id="m2")
    record_action(tmp_path, "miss", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                     "price": 10.0, "qty": 1000, "action_id": "m1"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["miss"]
    assert node["match"] is False
    assert node["only_in_ledger"] == ["m2"]
    assert node["n_only_in_ledger"] == 1
    assert "only_in_outbox" not in node
    assert rep["ledger_outbox_all_linked"] is False
    assert rep["all_match"] is True, "文件↔SQLite影子副本本身仍一致, 不该被这个独立检查污染"


def test_ledger_outbox_ghost_outbox_is_detected(tmp_path):
    """outbox有、账本没有(幽灵委托, 决策了但没记账) —— 必须精确报出id。"""
    record_action(tmp_path, "ghost", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                      "price": 10.0, "qty": 1000, "action_id": "g1"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["ghost"]
    assert node["match"] is False
    assert node["only_in_outbox"] == ["g1"]
    assert node["n_only_in_outbox"] == 1
    assert "only_in_ledger" not in node


def test_ledger_outbox_blank_action_id_is_not_alarmed(tmp_path):

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_blank")
    acc.buy("600000", 10.0, 1000, source_action_id="b1")
    record_action(tmp_path, "blank", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                      "price": 10.0, "qty": 1000, "action_id": "b1"})

    record_action(tmp_path, "blank", {"date": "2026-08-20", "side": "BUY", "code": "000001",
                                      "price": 8.0, "qty": 500, "action_id": ""})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["blank"]
    assert node["match"] is True, "空编号outbox行不该被当成真幽灵委托报警"
    assert "only_in_outbox" not in node
    assert node["outbox_has_blank_action_id"] is True, \
        "但也不能静默吞掉——如实记一笔存量数据里有这个情况"


def test_ledger_outbox_blank_does_not_mask_real_ghost(tmp_path):
    """空编号行不该顶替/掩盖掉同一个模型里**真正的**幽灵委托——两者必须同时报出来,
    不能因为过滤了空编号就连带把有真实编号的幽灵委托也滤掉。"""
    record_action(tmp_path, "mixed", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                      "price": 10.0, "qty": 1000, "action_id": ""})
    record_action(tmp_path, "mixed", {"date": "2026-08-26", "side": "BUY", "code": "000001",
                                      "price": 8.0, "qty": 500, "action_id": "real_ghost_1"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["mixed"]
    assert node["match"] is False, "真实幽灵委托依然要报警, 不能被空编号过滤连带滤掉"
    assert node["only_in_outbox"] == ["real_ghost_1"]
    assert node["n_only_in_outbox"] == 1
    assert node["outbox_has_blank_action_id"] is True


def test_ledger_outbox_reversal_records_are_not_alarmed(tmp_path):

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_rev")
    acc.buy("600525", 5.56, 1800, source_action_id="sell_orig")
    acc.mark_available("600525")
    acc.sell("600525", 5.56, 1800, source_action_id="sell_orig2")

    record_action(tmp_path, "rev", {"date": "2026-08-25", "side": "BUY", "code": "600525",
                                    "price": 5.56, "qty": 1800, "action_id": "sell_orig"})
    record_action(tmp_path, "rev", {"date": "2026-08-25", "side": "SELL", "code": "600525",
                                    "price": 5.56, "qty": 1800, "action_id": "sell_orig2"})

    acc.buy("600525", 5.56, 1800, source_action_id="restore_sell_orig2",
            meta={"reversal_of": "sell_orig2"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["rev"]
    assert node["match"] is True, "冲正记录不应触发报警"
    assert "only_in_ledger" not in node
    assert node["reversal_ids"] == ["restore_sell_orig2"]
    assert node["n_reversal"] == 1


def test_ledger_outbox_reversal_self_healed_into_outbox_is_not_alarmed(tmp_path):

    acc = PaperAccount(tmp_path, initial_cash=100000.0, account_id="model_selfheal")
    acc.buy("600525", 5.56, 1800, source_action_id="sh_orig")
    acc.mark_available("600525")
    acc.sell("600525", 5.56, 1800, source_action_id="sh_sell")
    acc.buy("600525", 5.56, 1800, source_action_id="restore_sh_sell",
            meta={"reversal_of": "sh_sell"})
    record_action(tmp_path, "selfheal", {"date": "2026-08-25", "side": "BUY", "code": "600525",
                                         "price": 5.56, "qty": 1800, "action_id": "sh_orig"})
    record_action(tmp_path, "selfheal", {"date": "2026-08-25", "side": "SELL", "code": "600525",
                                         "price": 5.56, "qty": 1800, "action_id": "sh_sell"})

    record_action(tmp_path, "selfheal", {"date": "2026-08-25", "side": "BUY", "code": "600525",
                                         "price": 5.56, "qty": 1800,
                                         "action_id": "restore_sh_sell", "reason": "补录(崩溃恢复)"})
    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["selfheal"]
    assert node["match"] is True, "自愈补录的冲正outbox条目不应触发报警"
    assert "only_in_outbox" not in node
    assert node["reversal_ids"] == ["restore_sh_sell"]


def test_ledger_outbox_follower_extra_id_is_detected(tmp_path):
    '跟随者账本 source_action_id 应是模型 outbox action_id 的子集(fan-out语义)'
    macc = PaperAccount(tmp_path, initial_cash=300000.0, account_id="model_fo2")
    macc.buy("600000", 10.0, 1000, source_action_id="f1")
    record_action(tmp_path, "fo2", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                    "price": 10.0, "qty": 1000, "action_id": "f1"})
    save_follows(tmp_path, {"bob": {"model_id": "fo2", "account_id": "user_bob_fo2",
                                    "start_ledger_idx": 0, "consumed_ledger_idx": 0}})
    uacc = PaperAccount(tmp_path, initial_cash=30000.0, account_id="user_bob_fo2")
    uacc.buy("600000", 5.0, 100, meta={"seed_sync": True})
    uacc.buy("600001", 10.0, 100, source_action_id="f1")
    uacc.buy("600002", 8.0, 100, source_action_id="stray_id")
    uacc.buy("600002", 8.0, 100, source_action_id="restore_stray2")

    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["fo2"]
    assert node["match"] is False
    followers = node["followers_only_in_ledger"]
    assert followers["user_bob_fo2"]["only_in_ledger"] == ["stray_id"]
    assert followers["user_bob_fo2"]["n_only_in_ledger"] == 1


def test_ledger_outbox_full_matrix_matches_exact_ids(tmp_path):
    """组合场景(变异验证的主断言目标): 正常配对 + 1条账本漏outbox +
    1条outbox幽灵 + 1条冲正记录, 一次性核对巡检精确区分四者。"""
    acc = PaperAccount(tmp_path, initial_cash=200000.0, account_id="model_mix")
    acc.buy("600000", 10.0, 1000, source_action_id="ok1")
    acc.mark_available("600000")
    acc.sell("600000", 11.0, 1000, source_action_id="ok1_sell")
    acc.buy("000001", 12.0, 500, source_action_id="leak1")
    acc.buy("000002", 8.0, 300, source_action_id="restore_ok1_sell")

    record_action(tmp_path, "mix", {"date": "2026-08-26", "side": "BUY", "code": "600000",
                                    "price": 10.0, "qty": 1000, "action_id": "ok1"})
    record_action(tmp_path, "mix", {"date": "2026-08-26", "side": "SELL", "code": "600000",
                                    "price": 11.0, "qty": 1000, "action_id": "ok1_sell"})
    record_action(tmp_path, "mix", {"date": "2026-08-26", "side": "BUY", "code": "000003",
                                    "price": 6.0, "qty": 200, "action_id": "ghost1"})

    rep = cs.consistency_report(tmp_path)
    node = rep["ledger_outbox"]["mix"]
    assert node["match"] is False
    assert node["only_in_ledger"] == ["leak1"]
    assert node["n_only_in_ledger"] == 1
    assert node["only_in_outbox"] == ["ghost1"]
    assert node["n_only_in_outbox"] == 1
    assert node["reversal_ids"] == ["restore_ok1_sell"]
    assert node["n_reversal"] == 1
    assert node["ledger"] == 3
    assert node["outbox"] == 3
