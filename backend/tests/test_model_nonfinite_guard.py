'非有限数(Infinity/NaN)不得进入模型库'
from __future__ import annotations

import json
import math

import pytest

from app.services.quant_models import Genome, ModelStore, QuantModel

INF = float("inf")
NAN = float("nan")


@pytest.fixture()
def store(tmp_path) -> ModelStore:
    return ModelStore(str(tmp_path))


def _mk(mid: str = "m_t", **kw) -> QuantModel:
    return QuantModel(id=mid, name="测试模型", source="evolution",
                      genome=Genome(strategy_id="bar_nn", params={"in_rank": 7}), **kw)


def _curve(n: int = 5) -> list[dict]:
    return [{"date": f"2026-07-{d:02d}", "equity": 1_000_000.0 + d} for d in range(1, n + 1)]


def test_bare_infinity_literal_parses_by_default():
    """确认威胁模型成立: 攻击面不是"谁会传 float('inf')", 而是 JSON 文本本身。"""
    d = json.loads('{"sharpe": Infinity, "pbo": NaN}')
    assert d["sharpe"] == INF
    assert math.isnan(d["pbo"])


@pytest.mark.parametrize("pos", [0, 2, 4], ids=["首点", "中段", "末点"])
@pytest.mark.parametrize("bad", [INF, -INF, NAN], ids=["inf", "-inf", "nan"])
def test_nonfinite_in_curve_rejected(store, pos, bad):
    """中段最阴: metrics 仍全是有限值, 只有曲线里那一点是毒。"""
    curve = _curve()
    curve[pos]["equity"] = bad
    with pytest.raises(ValueError):
        store.save(_mk(backtest_curve=curve))
    assert store.get("m_t") is None


@pytest.mark.parametrize("bad", [0.0, -1.0], ids=["零净值", "负净值"])
def test_nonpositive_equity_rejected(store, bad):
    """净值 <= 0 不是合法净值曲线: 收益率/回撤都按比值算, 会算出 -100% 或除零。"""
    curve = _curve()
    curve[1]["equity"] = bad
    with pytest.raises(ValueError):
        store.save(_mk(backtest_curve=curve))


@pytest.mark.parametrize("bad", ["", "not-a-date", "2026-13-99"])
def test_unparseable_curve_date_rejected(store, bad):
    curve = _curve()
    curve[1]["date"] = bad
    with pytest.raises(ValueError):
        store.save(_mk(backtest_curve=curve))


def test_curve_accepts_value_key_alias(store):
    """曲线点历史上有 {date,value} 与 {date,equity} 两种键, 都要能存。"""
    curve = [{"date": f"2026-07-0{d}", "value": 1000.0 + d} for d in range(1, 4)]
    assert store.save(_mk(backtest_curve=curve)) is not None
    assert len(store.get("m_t").backtest_curve) == 3


@pytest.mark.parametrize("fieldname", [
    "sharpe", "total_return", "annual_return", "max_drawdown", "win_rate", "dsr", "pbo",
])
@pytest.mark.parametrize("bad", [INF, -INF, NAN], ids=["inf", "-inf", "nan"])
def test_nonfinite_in_metrics_rejected(store, fieldname, bad):
    m = _mk()
    setattr(m.metrics, fieldname, bad)
    with pytest.raises(ValueError):
        store.save(m)


@pytest.mark.parametrize("bad", [INF, -INF, NAN], ids=["inf", "-inf", "nan"])
def test_nonfinite_initial_capital_rejected(store, bad):
    """set_listed 的 `max(10_000.0, float(cap))` 放行 inf(nan 被 max 语义**意外**挡住,
    不是设计) —— 所以校验不能挂在那条路上, 必须在 save()。"""
    with pytest.raises(ValueError):
        store.save(_mk(initial_capital=bad))


@pytest.mark.parametrize("bad", [0.0, -5.0], ids=["零", "负"])
def test_nonpositive_initial_capital_rejected(store, bad):
    with pytest.raises(ValueError):
        store.save(_mk(initial_capital=bad))


@pytest.mark.parametrize("bad", [INF, NAN], ids=["inf", "nan"])
def test_nonfinite_in_genome_rejected(store, bad):
    m = _mk()
    m.genome.max_exposure_pct = bad
    with pytest.raises(ValueError):
        store.save(m)

    m2 = _mk("m_t2")
    m2.genome.stop_loss = bad
    with pytest.raises(ValueError):
        store.save(m2)


def test_nonfinite_nested_in_params_rejected(store):
    """genome.params / lineage 是自由 dict —— 逐字段列举必然漏, 所以校验是递归的。"""
    m = _mk()
    m.genome.params = {"in_rank": 7, "thresholds": [0.1, INF]}
    with pytest.raises(ValueError):
        store.save(m)

    m2 = _mk("m_t2")
    m2.lineage = {"parent": {"fitness": NAN}}
    with pytest.raises(ValueError):
        store.save(m2)


def test_stop_loss_string_rejected():
    """`stop_loss=g.get("stop_loss")` 原样取值 → 字符串能进对象, 再被 evaluate_model
    带进回测配置 `overrides["stop_loss"]`。"""
    with pytest.raises(ValueError):
        QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s", "stop_loss": "abc"}})


def test_stop_loss_numeric_string_coerced():
    m = QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s", "stop_loss": "-0.08"}})
    assert m.genome.stop_loss == -0.08
    assert isinstance(m.genome.stop_loss, float)


def test_stop_loss_none_preserved():
    """None 是合法值(不设止损), 不能被 float() 变成 0.0 —— evaluate_model 用
    `is not None` 判断要不要下发 overrides。"""
    m = QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s"}})
    assert m.genome.stop_loss is None


@pytest.mark.parametrize("bad", ["Infinity", "NaN"])
def test_stop_loss_nonfinite_string_rejected(bad):
    """float("Infinity") 是**成功**的 —— 光加 float() 挡不住, 还要过有限数校验。"""
    with pytest.raises(ValueError):
        QuantModel.from_json({"id": "m_t", "genome": {"strategy_id": "s", "stop_loss": bad}})


def test_from_json_bare_infinity_metric_rejected_on_save(store):
    """端到端: 走 import 那条路(json.loads 文本 → from_json → save)。"""
    payload = json.loads(
        '{"id": "m_poison", "name": "毒", "genome": {"strategy_id": "s"},'
        ' "metrics": {"sharpe": Infinity}}'
    )
    with pytest.raises(ValueError):
        store.save(QuantModel.from_json(payload))
    assert store.get("m_poison") is None


def test_normal_model_roundtrips(store):
    m = _mk(initial_capital=300_000.0, backtest_curve=_curve(), note="正常")
    m.metrics.sharpe = 1.83
    m.metrics.max_drawdown = -0.1234
    m.genome.stop_loss = -0.08
    m.metrics.pbo = None
    store.save(m)

    got = store.get("m_t")
    assert got.metrics.sharpe == 1.83
    assert got.metrics.max_drawdown == -0.1234
    assert got.genome.stop_loss == -0.08
    assert got.metrics.pbo is None
    assert got.initial_capital == 300_000.0
    assert len(got.backtest_curve) == 5


def test_empty_curve_and_zero_metrics_allowed(store):
    """新建/播种模型: 无曲线 + 指标全 0, 必须能存(0.0 是有限数, 不是坏值)。"""
    assert store.save(_mk()) is not None
    assert store.get("m_t").metrics.sharpe == 0.0


def test_saved_file_is_strict_json(store):
    """落盘产物必须能被 `allow_nan=False` 解析 —— 这正是 Starlette 序列化响应的口径。"""
    m = _mk(backtest_curve=_curve())
    m.metrics.sharpe = 2.5
    store.save(m)
    raw = (store.dir / "m_t.json").read_text(encoding="utf-8")
    json.loads(raw, parse_constant=_reject_constant)
    assert json.dumps(json.loads(raw), allow_nan=False)


def _reject_constant(name: str):
    raise AssertionError(f"落盘 JSON 含非法常量: {name}")


def test_allow_nan_false_is_last_line_of_defense(store, monkeypatch):
    """纵深防御: 万一将来新增字段漏检, 宁可**写失败**也不要写出非法 JSON 让读取方 500。

    把递归校验掏空来模拟"漏检", 落盘那行的 allow_nan=False 仍须拦下。
    """
    import app.services.quant_models as qm

    monkeypatch.setattr(qm, "_assert_all_finite", lambda *a, **k: None)
    m = _mk()
    m.metrics.sharpe = INF
    with pytest.raises(ValueError):
        store.save(m)
    assert not (store.dir / "m_t.json").exists()


def test_rejected_save_does_not_clobber_existing(store):
    """坏数据不能把库里已有的好模型改坏(import overwrite=true 会走到这)。"""
    good = _mk(initial_capital=300_000.0)
    good.metrics.sharpe = 1.5
    store.save(good)

    bad = _mk(initial_capital=300_000.0)
    bad.metrics.sharpe = INF
    with pytest.raises(ValueError):
        store.save(bad)

    assert store.get("m_t").metrics.sharpe == 1.5


def _import(store: ModelStore, payload: dict) -> dict:

    from types import SimpleNamespace

    from app.api.models import import_models

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=str(store.dir.parent))))))
    return import_models(req, payload)


def test_poisoned_import_rejected_and_list_stays_serializable(store):
    """污染模型记 failed, 干净模型照常入库, 列表仍能按 Starlette 的口径序列化。"""
    payload = json.loads('''{"models": [
      {"id": "m_clean", "name": "干净", "genome": {"strategy_id": "s"},
       "metrics": {"sharpe": 1.2}},
      {"id": "m_poison", "name": "毒", "genome": {"strategy_id": "s"},
       "metrics": {"sharpe": Infinity}}
    ]}''')
    r = _import(store, payload)

    assert r["format"] == "native_backup"
    assert r["imported"] == 1 and r["failed"] == 1
    assert {m.id for m in store.list()} == {"m_clean"}


    assert json.dumps([m.to_json() for m in store.list()], allow_nan=False)


def test_curve_poison_does_not_leak_into_metrics(store):
    """save() 里"从曲线补算指标"在校验之前跑: inf 曲线点算出的 rets 是 nan
    (inf/inf), 且 `round(nan, 2)` 不抛 —— 所以校验必须在补算**之后**。"""
    curve = _curve()
    curve[2]["equity"] = INF
    with pytest.raises(ValueError):
        store.save(_mk(backtest_curve=curve))
    assert store.get("m_t") is None
