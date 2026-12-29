from __future__ import annotations

import pytest

from app.services.safe_ids import UnsafeEntityId
from app.strategy import config as strategy_config


def test_load_override_cannot_traverse(tmp_path):
    data_dir = tmp_path / "data"
    outside = data_dir / "user_data"
    outside.mkdir(parents=True)
    (outside / "secret.json").write_text('{"leaked": true}', encoding="utf-8")

    got = strategy_config.load_override(data_dir, "../secret")
    assert got == {}, f"穿越读成功了, 泄露内容: {got}"


def test_load_override_empty_id_returns_empty(tmp_path):
    """空 id 是真实入参(未选中策略时前端可能传空), 必须安静地返回 {}。"""
    data_dir = tmp_path / "data"
    assert strategy_config.load_override(data_dir, "") == {}


def test_delete_override_cannot_traverse(tmp_path):
    data_dir = tmp_path / "data"
    outside = data_dir / "user_data"
    outside.mkdir(parents=True)
    victim = outside / "important.json"
    victim.write_text('{"important": true}', encoding="utf-8")

    strategy_config.delete_override(data_dir, "../important")

    assert victim.exists(), f"穿越删除成功, {victim} 被删掉了"


@pytest.mark.parametrize("bad_id", ["../pwned", "../../etc/evil", "a/b"])
def test_save_override_rejects_bad_id(tmp_path, bad_id):
    data_dir = tmp_path / "data"
    with pytest.raises(UnsafeEntityId):
        strategy_config.save_override(data_dir, bad_id, {"params": {"x": 1}})
    assert not (tmp_path / "pwned.json").exists()
    assert not (tmp_path / "etc" / "evil.json").exists()


def test_run_endpoint_does_not_leak_arbitrary_file_via_strategy_id(tmp_path):
    '回归报告点名的具体路径: load_override 在 engine.run() 校验**之前**执行,'
    import types

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import strategy as strat_api
    from app.strategy.engine import StrategyResult

    data_dir = tmp_path / "data"
    outside = data_dir / "user_data"
    outside.mkdir(parents=True)
    (outside / "secret.json").write_text('{"params": {"leaked_field": "yes"}}', encoding="utf-8")

    class _FakeEngine:
        """存在这个策略, 且把收到的 params 原样回显——用来暴露"穿越读到的内容
        是否真的被并入了 params"这件事, 而不是被下游的"策略不存在"错误掩盖。"""
        def run(self, strategy_id, as_of, params=None, **kw):
            return StrategyResult(as_of=as_of, strategy_id=strategy_id,
                                  rows=[dict(params or {})], total=1)

    app = FastAPI()
    app.include_router(strat_api.router)
    app.state.strategy_engine = _FakeEngine()
    app.state.repo = types.SimpleNamespace(store=types.SimpleNamespace(data_dir=data_dir))
    c = TestClient(app)

    r = c.post("/api/strategies/run", json={
        "strategy_id": "../secret", "as_of": "2026-08-01",
    })
    assert r.status_code == 200, r.text
    assert "leaked_field" not in r.json()["rows"][0], (
        f"穿越读成功了, secret.json 的内容并入了 params: {r.json()}")


def test_normal_strategy_id_roundtrips(tmp_path):
    data_dir = tmp_path / "data"
    strategy_config.save_override(data_dir, "example_ma_golden_cross", {"params": {"min_turnover": 6.0}})

    got = strategy_config.load_override(data_dir, "example_ma_golden_cross")
    assert got == {"params": {"min_turnover": 6.0}}

    strategy_config.delete_override(data_dir, "example_ma_golden_cross")
    assert strategy_config.load_override(data_dir, "example_ma_golden_cross") == {}
