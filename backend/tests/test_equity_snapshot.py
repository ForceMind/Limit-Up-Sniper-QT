'每日盯市权益快照'
from __future__ import annotations

import json

from app.services import equity_snapshot as es
from app.services.live_metrics import compute
from app.services.paper_account import PaperAccount


class _M:
    def __init__(self, mid="m_e", cap=100_000.0):
        self.id = mid
        self.initial_capital = cap


def test_record_and_load_roundtrip(tmp_path):
    es.record(tmp_path, "model_a", cash=50_000, market_value=60_000, initial=100_000,
              as_of="2026-07-28")
    es.record(tmp_path, "model_a", cash=40_000, market_value=55_000, initial=100_000,
              as_of="2026-07-29")
    rows = es.load(tmp_path, "model_a")
    assert [r["date"] for r in rows] == ["2026-07-28", "2026-07-29"]
    assert rows[0]["total"] == 110_000 and rows[1]["total"] == 95_000


def test_same_day_overwrites_not_appends(tmp_path):
    """盘后 job 可能重跑/补跑 —— 同日两条会让回撤算出锯齿。"""
    es.record(tmp_path, "model_b", cash=1, market_value=1, initial=2, as_of="2026-07-29")
    es.record(tmp_path, "model_b", cash=10, market_value=10, initial=2, as_of="2026-07-29")
    rows = es.load(tmp_path, "model_b")
    assert len(rows) == 1 and rows[0]["total"] == 20


def test_drawdown_from_real_equity_curve(tmp_path):
    """核心: 全程未平仓的浮亏必须体现在回撤里。"""
    for d, mv in (("2026-07-20", 100_000), ("2026-07-21", 130_000),
                  ("2026-07-22", 80_000), ("2026-07-23", 90_000)):
        es.record(tmp_path, "model_c", cash=0, market_value=mv, initial=100_000, as_of=d)
    rows = es.load(tmp_path, "model_c")

    assert abs(es.drawdown(rows) - (130_000 - 80_000) / 130_000) < 1e-6


def test_drawdown_includes_intraday_current(tmp_path):
    """当日盘中还没落快照时, 传 current_total 让"正在发生的回撤"也看得到。"""
    es.record(tmp_path, "model_d", cash=0, market_value=100_000, initial=100_000,
              as_of="2026-07-28")
    assert es.drawdown(es.load(tmp_path, "model_d")) == 0.0
    assert abs(es.drawdown(es.load(tmp_path, "model_d"), current_total=60_000) - 0.4) < 1e-6


def test_drawdown_counts_loss_before_first_snapshot(tmp_path):
    '⚠️ 曲线起点必须是**初始资金**, 不是第一个快照'
    es.record(tmp_path, "model_head", cash=0, market_value=92_000, initial=100_000,
              as_of="2026-07-29")
    assert abs(es.drawdown(es.load(tmp_path, "model_head")) - 0.08) < 1e-6


def test_drawdown_single_snapshot_deep_loss(tmp_path):
    """只有一个快照且大幅浮亏 —— 原来恒为 0(曲线只有一个点, 自己就是峰值)。"""
    es.record(tmp_path, "model_one", cash=0, market_value=80_000, initial=100_000,
              as_of="2026-07-29")
    assert abs(es.drawdown(es.load(tmp_path, "model_one")) - 0.2) < 1e-6


def test_drawdown_start_does_not_fabricate_gain_case(tmp_path):
    """反向保证: 一路上涨不能因为补了起点就凭空冒出回撤。"""
    for d, mv in (("2026-07-28", 110_000), ("2026-07-29", 130_000)):
        es.record(tmp_path, "model_up", cash=0, market_value=mv, initial=100_000, as_of=d)
    assert es.drawdown(es.load(tmp_path, "model_up")) == 0.0


def test_drawdown_falls_back_when_initial_absent(tmp_path):
    """旧行(没有 initial 字段)不能因此崩掉, 退回"首个快照当起点"的老行为。"""
    p = tmp_path / "equity" / "model_old.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"date":"2026-07-28","total":100}\n{"date":"2026-07-29","total":80}\n',
                 encoding="utf-8")
    assert abs(es.drawdown(es.load(tmp_path, "model_old")) - 0.2) < 1e-6


def test_corrupt_line_does_not_kill_the_curve(tmp_path):
    """一行坏掉不该让整条曲线消失(观测产物必须能带伤工作)。"""
    p = tmp_path / "equity" / "model_e.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"date":"2026-07-28","total":100}\n这不是JSON\n'
                 '{"date":"2026-07-29","total":80}\n', encoding="utf-8")
    rows = es.load(tmp_path, "model_e")
    assert len(rows) == 2 and abs(es.drawdown(rows) - 0.2) < 1e-6


def test_missing_file_is_empty_not_error(tmp_path):
    assert es.load(tmp_path, "never_existed") == []
    assert es.drawdown([]) == 0.0


def test_live_metrics_prefers_equity_curve(tmp_path):
    """有快照就按真实权益曲线算回撤, 并标明来源。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_lm")
    acc.buy("600000", 10.0, 1000)
    for d, mv in (("2026-07-27", 100_000), ("2026-07-28", 120_000),
                  ("2026-07-29", 70_000)):
        es.record(tmp_path, "model_lm", cash=0, market_value=mv, initial=100_000, as_of=d)

    r = compute(tmp_path, _M("lm"), last_prices={"600000": 10.0})
    assert r["drawdown_source"] == "equity_curve" and r["equity_days"] == 3
    assert r["max_drawdown"] > 0.4, "峰值12万→谷底7万应约 -41.7%"


def test_live_metrics_falls_back_without_snapshots(tmp_path):
    """没有快照(新账户)时回退旧口径, 且**明确标出**来源不同 —— 别让两者看起来一样可信。"""
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_lf")
    acc.buy("600000", 10.0, 1000)
    r = compute(tmp_path, _M("lf"), last_prices={"600000": 5.0})
    assert r["drawdown_source"] == "realized_only" and r["equity_days"] == 0
    assert r["max_drawdown"] > 0.04, "回退口径也必须含当前浮亏"


def test_both_drawdown_branches_agree_on_same_facts(tmp_path):
    '两条路必须同口径: 同一笔浮亏, 有快照和没快照算出的回撤应当**相同**'
    for aid in ("a", "b"):
        acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id=f"model_{aid}")
        acc.buy("600000", 10.0, 1000)

    acc_a = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_a")
    snap = acc_a.snapshot({"600000": 5.0})
    es.record(tmp_path, "model_a", cash=snap["cash"], market_value=snap["market_value"],
              initial=100_000.0, as_of="2026-07-29")

    ra = compute(tmp_path, _M("a"), last_prices={"600000": 5.0})
    rb = compute(tmp_path, _M("b"), last_prices={"600000": 5.0})
    assert ra["drawdown_source"] == "equity_curve"
    assert rb["drawdown_source"] == "realized_only"
    assert abs(ra["max_drawdown"] - rb["max_drawdown"]) < 1e-6, \
        f"两条路口径不一致: 快照={ra['max_drawdown']} 回退={rb['max_drawdown']}"
    assert ra["max_drawdown"] > 0.04


def test_snapshot_all_models_skips_accountless(tmp_path):
    """没账户的模型跳过, 单个失败不影响其他。"""
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    store = ModelStore(str(tmp_path))
    for mid in ("m_has", "m_none"):
        store.save(QuantModel(id=mid, name=mid, source="test",
                              genome=Genome(strategy_id="s"), metrics=ModelMetrics(),
                              initial_capital=100_000.0))
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0, account_id="model_m_has")
    acc.buy("600000", 10.0, 1000)

    n = es.snapshot_all_models(tmp_path, store, {"600000": 12.0}, as_of="2026-07-29")
    assert n["written"] == 1 and n["skipped"] == 1 and n["errors"] == 0
    rows = es.load(tmp_path, "model_m_has")
    assert len(rows) == 1 and rows[0]["market_value"] == 12_000.0


def test_snapshot_uses_account_own_initial(tmp_path):
    """initial 取账户自己的 initial_cash(与准入/回撤基线同一真源)。"""
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel
    store = ModelStore(str(tmp_path))
    store.save(QuantModel(id="m_i", name="m_i", source="test",
                          genome=Genome(strategy_id="s"), metrics=ModelMetrics(),
                          initial_capital=999_999.0))
    p = tmp_path / "paper"
    p.mkdir(parents=True, exist_ok=True)
    (p / "model_m_i.json").write_text(json.dumps({
        "cash": 30_000.0, "initial_cash": 30_000.0, "positions": {}, "trades": []}),
        encoding="utf-8")
    es.snapshot_all_models(tmp_path, store, {}, as_of="2026-07-29")
    assert es.load(tmp_path, "model_m_i")[0]["initial"] == 30_000.0
