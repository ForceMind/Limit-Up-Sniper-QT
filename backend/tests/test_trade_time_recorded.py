from __future__ import annotations

import inspect
import re

import pytest

from app.services.trade_calendar import close_hms


_TRADING_MODULES = ("model_runner", "bar_nn_live", "intraday_signal")


def _strip_comments(src: str) -> str:
    '剥掉注释, 只留真代码'
    return _blank_tokens(src, comments=True, strings=False)


def _strip_comments_and_strings(src: str) -> str:
    '再进一步把**字符串字面量**(含 docstring)也抹掉'
    return _blank_tokens(src, comments=True, strings=True)


def _blank_tokens(src: str, *, comments: bool, strings: bool) -> str:
    import io
    import tokenize

    lines = src.splitlines()
    cuts: list[tuple[int, int, int, int]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if (comments and tok.type == tokenize.COMMENT) or \
               (strings and tok.type == tokenize.STRING):
                cuts.append((tok.start[0] - 1, tok.start[1], tok.end[0] - 1, tok.end[1]))
    except (tokenize.TokenError, IndentationError):
        return src
    for r0, c0, r1, c1 in reversed(cuts):
        if r0 == r1:
            lines[r0] = lines[r0][:c0] + " " * (c1 - c0) + lines[r0][c1:]
        else:
            lines[r0] = lines[r0][:c0]
            for r in range(r0 + 1, r1):
                lines[r] = ""
            lines[r1] = " " * c1 + lines[r1][c1:]
    return "\n".join(lines)


def test_close_hms_derives_from_sessions_not_hardcoded():
    '收盘时刻必须从交易时段表派生'
    from app.services import trade_calendar as tc

    assert close_hms() == "15:00:00"
    src = inspect.getsource(tc.close_hms)
    assert "_SESSIONS" in src, "close_hms 没从 _SESSIONS 派生, 是手抄的常量"


def test_daily_model_trades_carry_close_time(tmp_path, monkeypatch):
    """日线模型买入落账本时带 time, 且 = 收盘时刻(不是 job 跑完的墙钟)。"""
    import json
    from datetime import date

    from app.services.model_runner import DailyRoute
    from app.services.model_runtime import RunContext, RuntimeLedger
    from app.services.paper_account import PaperAccount
    from app.services.quant_models import Genome, ModelMetrics, ModelStore, QuantModel

    m = QuantModel(
        id="m_timetest", name="成交时刻用例", source="test",
        genome=Genome(strategy_id="s_test", params={}, holding_days=5,
                      max_positions=1, max_exposure_pct=1.0),
        metrics=ModelMetrics(sharpe=1.0), listed=True, status="active",
        initial_capital=100_000.0)
    ModelStore(str(tmp_path)).save(m)
    acc = PaperAccount(str(tmp_path), initial_cash=100_000.0,
                       account_id=f"model_{m.id}")

    import app.services.risk_gateway as rg

    class _Gate:
        def __init__(self, *a, **k):
            pass

        def evaluate_order(self, *, account, positions, order):
            return {"approved": True, "reasons": []}

    monkeypatch.setattr(rg, "RiskGateway", _Gate)

    route = DailyRoute(strategy_engine=None, names={"600000": "测试股"})
    ledger = RuntimeLedger(str(tmp_path), m, acc)
    ctx = RunContext(data_dir=str(tmp_path), as_of=date(2026, 8, 6),
                     last_prices={"600000": 10.0})
    route._buy_signals(m, ctx, ledger, rows=[{"symbol": "600000", "score": 1.0}],
                       held_codes=set(), slots=1)

    trades = json.loads((tmp_path / "paper" / f"model_{m.id}.json")
                        .read_text(encoding="utf-8"))["trades"]
    assert trades, "没有成交, 用例前提不成立"
    assert trades[0].get("time") == close_hms(), (
        f"日线成交没带收盘时刻: {trades[0].get('time')!r} != {close_hms()!r}")


@pytest.mark.parametrize("modname", _TRADING_MODULES)
def test_every_ledger_order_passes_at_time(modname):
    '棘轮: 交易路径里每个 ledger.buy/sell 调用都要传 at_time'
    mod = __import__(f"app.services.{modname}", fromlist=["*"])
    src = _strip_comments(inspect.getsource(mod))

    for mobj in re.finditer(r"ledger\.(buy|sell)\(", src):
        start = mobj.end()
        depth, i = 1, start
        while i < len(src) and depth:
            depth += (src[i] == "(") - (src[i] == ")")
            i += 1
        call = src[start:i]
        line_no = src[:mobj.start()].count("\n") + 1
        assert "at_time" in call, (
            f"{modname}.py:{line_no} 的 ledger.{mobj.group(1)}() 没传 at_time —— "
            "该笔成交在流水里不会有时间")
