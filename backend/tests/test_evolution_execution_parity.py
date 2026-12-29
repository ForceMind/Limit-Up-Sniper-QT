"""模拟交易准入、交易日历及回测撮合的一致性。"""
from __future__ import annotations

import inspect
from datetime import date

import pytest

from app.services.quant_models import (
    Genome,
    ModelMetrics,
    QuantModel,
    listable_error,
)


def _model(sizing: str, strategy_id: str = "example_boll_breakout") -> QuantModel:
    return QuantModel(
        id="m_gate_test", name="上架闸用例", source="test",
        genome=Genome(strategy_id=strategy_id, params={}, holding_days=5,
                      max_positions=5, max_exposure_pct=1.0,
                      position_sizing=sizing),
        metrics=ModelMetrics(sharpe=1.0), listed=False, status="running",
        initial_capital=100_000.0)


def test_listing_gate_refuses_unsupported_sizing():
    """归档池里约半数模型带 score_weight 基因 —— 上架口必须拦住, 且给中文原因。"""
    err = listable_error(_model("score_weight"))
    assert err and "position_sizing" in err and any("一" <= c <= "鿿" for c in err)


def test_listing_gate_allows_nondaily_only():

    from app.services.quant_models import DAILY_STRATEGY_LIVE_READY
    assert DAILY_STRATEGY_LIVE_READY is False, "总闸开了就该回到'equal 日线可上架'的断言"
    assert "日线" in listable_error(_model("equal"))

    assert listable_error(_model("score_weight", strategy_id="intraday_news")) == ""


def test_both_listing_entrypoints_call_the_gate():
    '棘轮: 每个能让模型**开始交易**的入口都必须过 listable_error'
    import app.api.models as api_models
    import app.services.model_runner as mr
    import app.services.quant_models as qm
    for mod in (api_models, mr, qm):
        src = inspect.getsource(mod)
        assert "listable_error" in src, f"{mod.__name__} 的置交易态路径没过 listable_error 闸"


    from pathlib import Path as _P
    _pkg = _P(__file__).resolve().parent.parent / "app" / "api" / "remote"
    _src = "\n".join(f.read_text(encoding="utf-8") for f in sorted(_pkg.rglob("*.py")))
    assert "listable_error" in _src, "remote 包的置交易态路径没过 listable_error 闸"


def _trading_state_writers():
    '全仓扫描: 谁在把模型置成『会交易』的状态(listed=True 或 status=running)'
    import re
    from pathlib import Path
    app_dir = Path(__file__).resolve().parent.parent / "app"
    pat = re.compile(r"""\.listed\s*=\s*True|\.status\s*=\s*["']running["']""")
    hits = set()
    for f in app_dir.rglob("*.py"):
        for i, ln in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = ln.split("#")[0]
            if pat.search(code):
                hits.add(f.relative_to(app_dir).as_posix())
    return hits


def test_no_unknown_trading_state_writer():


    known = {"api/models.py", "api/remote/__init__.py", "services/quant_models.py",
             "services/model_runner.py", "api/remote/tasks/models_.py",
             "services/model_duplicate.py"}
    unknown = _trading_state_writers() - known
    assert not unknown, (
        f"发现未知的『置模型为交易态』入口: {sorted(unknown)} —— 它也必须过 listable_error, "
        "确认后把文件名加进本测试的 known 集合")


def test_held_trading_days_semantics():
    """交易日计数与回测撮合器 hold_days(入场日=0, 逐 bar +1)等价。"""
    from app.services.trade_calendar import trading_days_between

    def held(buy, tgt):
        return trading_days_between(buy, tgt) - 1

    assert held("2026-07-10", date(2026, 7, 10)) == 0, "买入当日=0(回测入场日 hold_days=0)"
    assert held("2026-07-10", date(2026, 7, 13)) == 1, "跨周末只算 1 个交易日"
    assert held("2026-07-08", date(2026, 7, 15)) == 5, "周三买→次周三 = 5 个交易日(自然日是7)"


def test_hold_one_zero_behavior_change():
    '在架模型全是 hold=1'
    from datetime import timedelta

    from app.services.trade_calendar import is_trading_day, trading_days_between

    d = date(2026, 7, 1)
    while d < date(2026, 8, 1):
        if is_trading_day(d):
            nxt = d + timedelta(days=1)
            while not is_trading_day(nxt):
                nxt += timedelta(days=1)
            old_held = (nxt - d).days
            new_held = trading_days_between(d, nxt) - 1
            assert (old_held >= 1) == (new_held >= 1) == True  # noqa: E712
        d += timedelta(days=1)


def test_model_runner_sell_loop_uses_trading_days():
    """棘轮: 到期卖出必须走 trading_days_between, 不许退回自然日差。"""
    import app.services.model_runner as mr
    src = inspect.getsource(mr)
    assert "trading_days_between" in src, "到期卖出退回了自然日计数"
    assert "(target - date.fromisoformat(buy_d)).days" not in src, (
        "自然日差的旧写法还在 —— GA 已按交易日语义训练基因, live 不跟就是新的 train≠live")


def test_matcher_slippage_default_single_sourced():
    from app.backtest.engine import MatcherConfig
    from app.backtest.execution import DAILY_MATCHER_SLIPPAGE_BPS
    from app.backtest.strategy import StrategyBacktestConfig

    assert MatcherConfig().slippage_bps == DAILY_MATCHER_SLIPPAGE_BPS
    assert StrategyBacktestConfig(
        strategy_id="s", symbols=None, start=date(2026, 1, 1), end=date(2026, 2, 1),
    ).slippage_bps == DAILY_MATCHER_SLIPPAGE_BPS


    assert DAILY_MATCHER_SLIPPAGE_BPS == 5.0


@pytest.mark.parametrize("modfile", ["engine.py", "strategy.py"])
def test_no_inline_slippage_literal(modfile):
    """棘轮: backtest 配置类里不许再出现内联的滑点默认字面量。"""
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app" / "backtest" / modfile
           ).read_text(encoding="utf-8")
    assert "slippage_bps: float = 5.0" not in src, f"{modfile} 又内联了滑点默认值"


def _score_weight_model(mid="m_gate_beh", *, listed=False, status="candidate"):
    m = QuantModel(
        id=mid, name="score_weight 用例", source="test",
        genome=Genome(strategy_id="example_boll_breakout", params={}, holding_days=5,
                      max_positions=5, max_exposure_pct=1.0,
                      position_sizing="score_weight"),
        metrics=ModelMetrics(sharpe=2.0), listed=listed, status=status,
        initial_capital=100_000.0)
    return m


def test_gate_covers_set_status_running(tmp_path, monkeypatch):
    """`status=running` 就已经在下单了(is_model_trading 认它), 必须被拦。"""
    from fastapi.testclient import TestClient

    from app.config import settings
    from app.datacore.repository import DataStore, KlineRepository
    from app.main import app
    from app.services import auth as auth_service
    from app.services.quant_models import ModelStore
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app.state.repo = KlineRepository(DataStore(tmp_path))
    auth_service.set_password("pw-123456")
    tok = auth_service.verify_and_create_session("pw-123456", username="admin")
    ModelStore(str(tmp_path)).save(_score_weight_model())

    c = TestClient(app)
    c.cookies.set("tf_session", tok)
    r = c.post("/api/models/m_gate_beh/status", json={"status": "running"})
    assert r.status_code == 422, f"score_weight 模型竟能进试运行: {r.status_code} {r.text[:200]}"
    assert "position_sizing" in r.text

    assert ModelStore(str(tmp_path)).get("m_gate_beh").status != "running"


def test_gate_covers_model_import_restore(tmp_path):
    """导入/恢复: 上传 JSON 里的 listed/status 是**外部输入**, 不能原样发布。

    不拒收(备份恢复丢数据代价更大), 而是降级为不可交易并如实报出来。
    """
    from app.services.quant_models import ModelStore, demote_if_not_listable
    m = _score_weight_model("m_imported", listed=True, status="active")
    reason = demote_if_not_listable(m)
    assert reason, "带 score_weight 的已上架模型被原样恢复了(会直接发布到用户端)"
    assert m.listed is False and m.status == "candidate"
    assert "降级" in (m.note or "")


    ok = _score_weight_model("m_ok", listed=True, status="active")
    ok.genome.strategy_id = "intraday_news"
    assert demote_if_not_listable(ok) == ""
    assert ok.listed is True

    ModelStore(str(tmp_path))


def test_evaluate_model_passes_holding_gene_too():
    """P0#2 的漏网路径: evaluate_model 写的是**用户可见指标**, 同样要传基因。"""
    captured = {}

    class _FakeSvc:
        def run(self, cfg):
            captured["cfg"] = cfg
            raise RuntimeError("捕获后即停")

    from app.services.quant_models import evaluate_model
    m = _score_weight_model("m_eval")
    m.genome.position_sizing = "equal"
    m.genome.holding_days = 2
    try:
        evaluate_model(m, backtest_service=_FakeSvc(),
                       start=date(2026, 1, 1), end=date(2026, 6, 30))
    except Exception:
        pass
    cfg = captured.get("cfg")
    assert cfg is not None, "没走到回测配置构造"
    assert (cfg.overrides or {}).get("max_hold_days") == 2, (
        "evaluate_model 没把 holding_days 基因传进撮合器 —— 模型卡/排序/DSR 会按策略"
        "常量(如10天)算, 而 live 按基因卖")
