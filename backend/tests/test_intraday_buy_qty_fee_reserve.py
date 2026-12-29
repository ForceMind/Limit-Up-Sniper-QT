"""模拟成交费用边界与决策拒绝原因记录。"""
from __future__ import annotations

import json

from app.services.decision_log import _path as _decision_log_path
from app.services.intraday_signal import _log_dec
from app.services.paper_account import PaperAccount, max_affordable_qty
from app.services.quant_models import Genome, QuantModel


def test_fee_aware_cap_avoids_ledger_rejection(tmp_path):

    acc = PaperAccount(tmp_path, initial_cash=50000.0, account_id="m_fee_cap")
    price = 10.0
    naive_qty = int(50000.0 / price // 100) * 100
    assert naive_qty == 5000, "场景本身失效了(裸算法应得5000股)"

    capped_qty = min(naive_qty, max_affordable_qty(float(acc.state["cash"]), price))
    assert capped_qty < naive_qty, "含费上限应比裸算法小, 否则没测到边界"

    r = acc.buy("600001", price, capped_qty, as_of="2026-09-07", allow_history=True)
    assert r["status"] == "ok", f"修复后的股数应能成交, 实际={r}"


def test_mutation_bare_qty_would_be_rejected_by_ledger(tmp_path):
    """变异: 用修复前的裸算法(不封顶)下单, 必须被账本以"现金不足"拒绝——证明
    上面的用例测到了这次修复要解决的边界, 不是凭空断言。"""
    acc = PaperAccount(tmp_path, initial_cash=50000.0, account_id="m_fee_cap_mut")
    naive_qty = int(50000.0 / 10.0 // 100) * 100
    r = acc.buy("600001", 10.0, naive_qty, as_of="2026-09-07", allow_history=True)
    assert r["status"] == "rejected" and r["reason"] == "现金不足", \
        "裸算法必须复现现金不足拒单, 否则本用例没测到修复前的bug"


def _model():
    return QuantModel(id="m_logdec", name="测试模型", source="test",
                      genome=Genome(strategy_id="s"), initial_capital=100000.0, listed=True)


def test_log_dec_reason_override_used_for_ledger_rejection(tmp_path):
    """账本拒单必须把真实拒因写进决策日志, 不能沿用 dec(入场决策)自己的 reason
    ——那时 dec["ok"] 已经是 True, 拒因来自账本层面(现金不足等), 与 dec 无关。"""
    from app.backtest.intraday_engine import IntradayConfig

    m = _model()
    dec = {"ok": True, "reason": ""}
    sig = {"ts": "2026-09-07T10:00:00", "title": "测试信号", "category": "行业动态"}
    cfg = IntradayConfig(initial_capital=m.initial_capital, max_positions=3)
    _log_dec(str(tmp_path), m, "600001", sig, dec, cfg, False, "rejected",
             price=10.0, qty=4900, reason_override="现金不足")

    lines = _decision_log_path(str(tmp_path)).read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    assert rec["decision"] == "rejected"
    assert rec["reason"] == "现金不足", f"应使用reason_override, 实际={rec['reason']!r}"
    assert rec["qty"] == 4900 and rec["price"] == 10.0


def test_log_dec_default_reason_unaffected_for_existing_callers(tmp_path):
    """不传 reason_override 时行为不变(既有调用方用 dec 自己的 reason, 经 _reason_cn
    翻译)——防止本次改动悄悄影响其它决策日志记录。"""
    from app.backtest.intraday_engine import IntradayConfig

    m = _model()
    dec = {"ok": False, "reason": "no_bar"}
    sig = {"ts": "2026-09-07T10:00:00", "title": "测试信号", "category": "行业动态"}
    cfg = IntradayConfig(initial_capital=m.initial_capital, max_positions=3)
    _log_dec(str(tmp_path), m, "600001", sig, dec, cfg, False, "rejected")

    lines = _decision_log_path(str(tmp_path)).read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    assert rec["reason"] != "", "既有调用方的reason不应变成空/被覆盖"
