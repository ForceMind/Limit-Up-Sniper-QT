'回归: _recommendations_payload 历史 as_of 绝不许冒充当下盘中信号'
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.api.user_bff.common import _recommendations_payload
from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
from app.strategy.engine import StrategyResult


def _write_today_signal(data_dir: Path, code: str = "600001") -> None:
    """写一条"今天"的盘中信号 —— 用于证明历史请求绝不会捡到它。"""
    now = date.today().isoformat()
    row = {
        "ts": f"{now} 10:00:00", "code": code, "title": "今日利好快讯",
        "reason": "今日利好原因", "category": "行业动态",
    }
    p = data_dir / "intraday_signals.jsonl"
    p.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")


class _FakeEngine:
    """极简策略引擎桩: 只对预先登记的日期返回非空行, 其余日期一律空(=没有历史数据)。"""

    def __init__(self, rows_by_iso_date: dict[str, list[dict]]):
        self._rows_by_date = rows_by_iso_date

    def run(self, strategy_id, as_of, params=None):
        rows = self._rows_by_date.get(as_of.isoformat(), [])
        return StrategyResult(as_of=as_of, strategy_id=strategy_id, rows=rows, scores={})


def _make_request(tmp_path: Path, engine=None) -> SimpleNamespace:
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=str(tmp_path)))
    app_state = SimpleNamespace(repo=repo, strategy_engine=engine or _FakeEngine({}))
    app = SimpleNamespace(state=app_state)
    return SimpleNamespace(app=app, state=SimpleNamespace(frontend_username=""))


def _listed_daily_model(mid: str = "m_daily_test") -> QuantModel:


    g = Genome(strategy_id="example_ma_golden_cross", params={}, max_positions=5, max_exposure_pct=0.8)
    return QuantModel(id=mid, name="日线测试模型", source="test", genome=g,
                      metrics=ModelMetrics(), listed=True, initial_capital=500000.0)


def test_historical_as_of_never_leaks_live_signal(tmp_path):
    """核心回归: 历史 as_of 即使今天确有盘中信号在流, 也绝不能拿到它。"""
    _write_today_signal(tmp_path)
    request = _make_request(tmp_path)
    past = "2020-01-01"

    body = _recommendations_payload(request, past)

    assert body["requested_date"] == past
    assert body["data_date"] == past, "历史请求的 data_date 被今天的盘中信号污染了"
    assert body["has_requested_date_data"] is False, "该历史日没有真实数据, 不该谎报 True"
    assert body["items"] == []
    assert all(it.get("action") != "盘中信号" for it in body["items"]), \
        "历史请求的结果里出现了盘中信号卡片 —— 今天的数据泄漏进了历史请求"
    assert body.get("data_scope") == "as_of", "历史日期必须如实标注 data_scope, 不能冒充当下"


def test_as_of_today_still_returns_live_signal(tmp_path):
    """防假阳性: 修复后 as_of=今天(以及不传)仍要正确拿到今天的盘中信号, 不能被误伤。"""
    _write_today_signal(tmp_path, code="600002")
    today_iso = date.today().isoformat()

    for as_of_value in ("", today_iso):
        request = _make_request(tmp_path)
        body = _recommendations_payload(request, as_of_value)
        assert body["data_date"] == today_iso
        assert body["has_requested_date_data"] is True
        assert len(body["items"]) == 1
        assert body["items"][0]["code"] == "600002"
        assert body["items"][0]["action"] == "盘中信号"
        assert "data_scope" not in body, "当下视图不该被打上历史 data_scope 标记"


def test_historical_as_of_with_genuine_historical_data_returns_it(tmp_path):
    """历史 as_of 若真有历史数据(日线策略回放算出来的), 必须正确返回 —— 不是一刀切清空。"""
    _write_today_signal(tmp_path, code="600003")
    hist_day = (date.today() - timedelta(days=30)).isoformat()

    store = ModelStore(str(tmp_path))
    model = _listed_daily_model()
    store.save(model)

    engine = _FakeEngine({hist_day: [{"symbol": "600004", "name": "历史候选股", "score": 77.0}]})
    request = _make_request(tmp_path, engine=engine)

    body = _recommendations_payload(request, hist_day)

    assert body["requested_date"] == hist_day
    assert body["data_date"] == hist_day
    assert body["has_requested_date_data"] is True
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["code"] == "600004"
    assert item["action"] == "买入候选", "历史数据必须来自日线策略回放, 不是盘中信号卡片形状"
    assert item["score"] == 77.0
    assert body.get("data_scope") == "as_of"
