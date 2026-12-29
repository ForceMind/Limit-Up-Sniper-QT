from __future__ import annotations

import types

import pytest

from app.api import qtadmin_users


class _FakeAccount:
    """记录构造时的 account_id 与调用 snapshot() 时收到的价格字典。"""

    instances: list[_FakeAccount] = []

    def __init__(self, dd, account_id: str):
        self.dd = dd
        self.account_id = account_id
        self.state = {"positions": _POSITIONS_BY_ACCOUNT.get(account_id, {})}
        self.snapshot_calls: list[dict] = []
        _FakeAccount.instances.append(self)

    def snapshot(self, last_prices: dict) -> dict:
        self.snapshot_calls.append(dict(last_prices))

        return {
            "total_asset": 100000.0,
            "cash": 50000.0,
            "positions": list(self.state["positions"].keys()),
            "total_pnl": 1234.0 if last_prices else 0.0,
        }


_POSITIONS_BY_ACCOUNT = {
    "acc_alice": {"600519": {}, "000001": {}},
    "acc_bob": {"000001": {}, "300750": {}},
}


@pytest.fixture(autouse=True)
def _reset_fake_instances():
    _FakeAccount.instances.clear()
    yield
    _FakeAccount.instances.clear()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("app.services.paper_account.PaperAccount", _FakeAccount)
    calls: list[list[str]] = []

    def _fake_last_prices(request, codes):
        calls.append(sorted(codes))
        return {c: 9.9 for c in codes}

    monkeypatch.setattr("app.api.compat._last_prices", _fake_last_prices)
    fake_request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(repo=None)))
    return types.SimpleNamespace(request=fake_request, price_calls=calls)


def test_codes_are_merged_and_fetched_once(env):
    """两个跟随账户持仓合并去重后只批量取价一次, 不是逐账户各打一次。"""
    items = [
        {"username": "alice"}, {"username": "bob"}, {"username": "carol"},
    ]
    follows = {
        "alice": {"model_id": "m1", "followed_at": "2026-09-01", "account_id": "acc_alice"},
        "bob": {"model_id": "m2", "followed_at": "2026-09-02", "account_id": "acc_bob"},
    }
    qtadmin_users.attach_follow_and_account(env.request, "/data", items, follows)

    assert len(env.price_calls) == 1, "价格必须只批量取一次, 不能逐账户各打一次"
    assert env.price_calls[0] == ["000001", "300750", "600519"], "合并去重后的代码集合不对"


def test_snapshot_receives_batched_prices_not_empty_dict(env):
    """每个账户 snapshot() 拿到的是批量价格字典, 不是空字典 —— 这是本次修复的核心断言。"""
    items = [{"username": "alice"}]
    follows = {"alice": {"model_id": "m1", "followed_at": "2026-09-01", "account_id": "acc_alice"}}
    qtadmin_users.attach_follow_and_account(env.request, "/data", items, follows)

    assert len(_FakeAccount.instances) == 1
    acc = _FakeAccount.instances[0]
    assert len(acc.snapshot_calls) == 1
    assert acc.snapshot_calls[0] != {}, "snapshot() 被传了空价格字典 —— 就是本次要修的那个 bug"
    assert acc.snapshot_calls[0] == {"600519": 9.9, "000001": 9.9}
    assert items[0]["account"]["total_pnl"] == 1234.0, "价格传对了, 假快照才会给出非零 pnl"


def test_no_follow_gives_none_account_not_zero():
    """没有跟随模型的用户 account 字段是 None, 不是"pnl=0 的假账户"。"""
    items = [{"username": "carol"}]
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(repo=None)))
    qtadmin_users.attach_follow_and_account(request, "/data", items, {})
    assert items[0]["following_model"] == ""
    assert items[0]["account"] is None


def test_account_construction_failure_isolated_per_user(monkeypatch):
    """一个账户构造失败, 不该连累其它用户拿不到账户信息(与原实现的 try/except 语义一致)。"""
    class _FlakyAccount(_FakeAccount):
        def __init__(self, dd, account_id: str):
            if account_id == "acc_broken":
                raise RuntimeError("模拟账户文件损坏")
            super().__init__(dd, account_id)

    monkeypatch.setattr("app.services.paper_account.PaperAccount", _FlakyAccount)
    monkeypatch.setattr("app.api.compat._last_prices", lambda request, codes: {c: 1.0 for c in codes})
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(repo=None)))

    items = [{"username": "broken_user"}, {"username": "alice"}]
    follows = {
        "broken_user": {"model_id": "m1", "followed_at": "x", "account_id": "acc_broken"},
        "alice": {"model_id": "m1", "followed_at": "x", "account_id": "acc_alice"},
    }
    qtadmin_users.attach_follow_and_account(request, "/data", items, follows)
    assert items[0]["account"] is None
    assert items[1]["account"] is not None
