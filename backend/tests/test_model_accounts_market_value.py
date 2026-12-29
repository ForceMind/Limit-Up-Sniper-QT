from __future__ import annotations

import types

from app.services.paper_account import PaperAccount
from app.services.quant_models import Genome, QuantModel


class _NoPriceDB:
    def execute(self, *_a, **_k):
        raise RuntimeError("测试环境无 kline_daily 表, 走缺价兜底")


def _fake_request(tmp_path, models):
    repo = types.SimpleNamespace(
        store=types.SimpleNamespace(data_dir=str(tmp_path)),
        db=_NoPriceDB(),
    )
    state = types.SimpleNamespace(repo=repo)

    class _Store:
        def list(self):
            return models

    import app.api.models as models_mod
    orig = models_mod._store
    models_mod._store = lambda _r: _Store()
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    return request, orig, models_mod


def test_model_accounts_exposes_market_value(tmp_path):
    m = QuantModel(id="m_mv", name="市值测试", source="evolution",
                   genome=Genome(strategy_id="news_driven", params={},
                                 holding_days=3, max_positions=5),
                   initial_capital=100_000.0, status="running", listed=True)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_mv")
    acc.buy("600000", 10.0, 1000)
    expected = acc.snapshot({})["market_value"]
    assert expected > 0, "测试前提: 买入后应有非零市值"

    from app.api.models import model_accounts
    request, orig, models_mod = _fake_request(tmp_path, [m])
    try:
        out = model_accounts(request)
    finally:
        models_mod._store = orig

    item = out["items"][0]
    assert "market_value" in item, "交易页持仓规模字段缺失"
    assert item["market_value"] == expected
