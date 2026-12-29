'买单统一准入'
from __future__ import annotations

import json

import pytest

from app.services import universe as U
from app.services.paper_account import PaperAccount

MAIN = "600000"
GEM = "300750"
STAR = "688001"
BSE = "833333"
ETF = "510300"
ETF_517 = "517001"


@pytest.fixture(autouse=True)
def _clear_cache():
    U._cache.update(cfg=None, mtime=0.0)
    yield
    U._cache.update(cfg=None, mtime=0.0)


def test_buy_enforces_universe_by_default(tmp_path):
    """模型账户不传 admission 即强制准入 —— 防止"新路径又漏一条"的结构保证。"""
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_d")
    assert acc.buy(MAIN, 10.0, 100)["status"] == "ok"
    for code in (STAR, BSE, ETF):
        r = acc.buy(code, 10.0, 100)
        assert r["status"] == "rejected", f"{code} 本应被范围拦截, 实得 {r}"
        assert r["reason"], "拒单必须带原因(供拒单流水/前端提示)"


def test_capital_gate_enforced_at_boundary(tmp_path):

    small = PaperAccount(str(tmp_path), initial_cash=30_000.0, account_id="small")
    big = PaperAccount(str(tmp_path), initial_cash=300_000.0, account_id="big")
    r = small.buy(GEM, 10.0, 100)
    assert r["status"] == "rejected" and "创业板" in r["reason"]
    assert big.buy(GEM, 10.0, 100)["status"] == "ok"


def test_backend_config_takes_effect_on_orders(tmp_path):
    """后台把北交所设为可交易后, 下单边界立即放行(证明读的是配置不是硬编码)。"""
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_c")
    assert acc.buy(BSE, 10.0, 100)["status"] == "rejected"

    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["boards"]["bse"] = True
    assert U.save(tmp_path, cfg, actor="t", confirm=True)["status"] == "ok"

    acc2 = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_c2")
    assert acc2.buy(BSE, 10.0, 100)["status"] == "ok"


def test_sell_is_never_blocked_by_scope(tmp_path):
    """范围收窄不能困住存量持仓 —— 卖出永远不过准入。"""
    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["boards"]["bse"] = True
    U.save(tmp_path, cfg, actor="t", confirm=True)
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_s")
    assert acc.buy(BSE, 10.0, 100)["status"] == "ok"
    acc.mark_available(BSE)

    cfg["tradable"]["boards"]["bse"] = False
    U.save(tmp_path, cfg, actor="t")
    acc2 = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_s")
    assert acc2.buy(BSE, 10.0, 100)["status"] == "rejected"
    assert acc2.sell(BSE, 11.0, 100)["status"] == "ok", "范围收窄后必须仍能清仓"


def test_manual_account_is_exempt(tmp_path):

    from app.services.paper_account import MANUAL_ACCOUNT_ID
    manual = PaperAccount(str(tmp_path), initial_cash=1_000_000.0,
                          account_id=MANUAL_ACCOUNT_ID)
    for code in (BSE, STAR, ETF):
        assert manual.buy(code, 10.0, 100)["status"] == "ok", f"手动买 {code} 不该被拦"

    model = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_z")
    assert model.buy(BSE, 10.0, 100)["status"] == "rejected"


def test_admission_false_opts_out(tmp_path):
    """显式关闭仅用于自检等场景(冒烟用 9xxxxx 假代码, 不属任何板块)。"""
    acc = PaperAccount(str(tmp_path), account_id="smoke", admission=False)
    assert acc.buy("900001", 10.0, 100)["status"] == "ok"


def test_etf_not_tradable_by_default_but_configurable(tmp_path):
    """ETF 曾在日线路径被显式绕过范围检查(唯一"谁都能买"的资产)。

    现默认不可交易(≡ 原 in_tradable "非股票一律不可交易"), 且可经配置打开。
    """
    acc = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_e")
    assert acc.buy(ETF, 10.0, 100)["status"] == "rejected"

    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["monitor"]["asset_types"]["etf"] = True
    cfg["tradable"]["asset_types"]["etf"] = True
    assert U.save(tmp_path, cfg, actor="t", confirm=True)["status"] == "ok"
    acc2 = PaperAccount(str(tmp_path), initial_cash=1_000_000.0, account_id="model_e2")
    assert acc2.buy(ETF, 10.0, 100)["status"] == "ok"


def test_load_never_hands_out_the_cache(tmp_path):
    """load() 必须返回副本 —— 范围配置是**下单准入的依据**, 调用方顺手改一下就会
    静默污染全进程能买什么, 且没有写盘/审计痕迹。"""
    cfg = json.loads(json.dumps(U.DEFAULT))
    U.save(tmp_path, cfg, actor="t")
    a = U.load(tmp_path)
    a["tradable"]["boards"]["bse"] = True
    a["tradable"]["capital_gates"]["gem_min_capital"] = 0
    b = U.load(tmp_path)
    assert b["tradable"]["boards"]["bse"] is False, "缓存被调用方污染了"
    assert b["tradable"]["capital_gates"]["gem_min_capital"] == 200_000

    d = U.load()
    d["tradable"]["boards"]["star"] = True
    assert U.DEFAULT["tradable"]["boards"]["star"] is False, "DEFAULT 常量被改写了"


def test_tradable_asset_types_must_be_subset_of_monitor():
    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["asset_types"]["etf"] = True
    assert any("etf" in e for e in U.validate(cfg))


def test_etf_classification_has_single_source():

    from app.backtest.execution import is_etf
    assert U.asset_type_of(ETF_517) == "etf"
    assert is_etf(ETF_517) is True
    for code in (ETF, "588000", "159919"):
        assert is_etf(code) is (U.asset_type_of(code) == "etf")


@pytest.mark.parametrize("mutate,expect", [
    (lambda c: c["tradable"].update(whitelist_star_kc50=True), "tradable.whitelist_star_kc50"),
    (lambda c: c["tradable"]["capital_gates"].update(gem_min_capital=50_000),
     "tradable.capital_gates.gem_min_capital"),
    (lambda c: c["tradable"].update(intraday_max_float_mktcap=2e11),
     "tradable.intraday_max_float_mktcap"),
])
def test_numeric_and_whitelist_widening_needs_confirm(tmp_path, mutate, expect):
    """原 _widened 只看布尔开关: 重开科创50白名单/调低资金门槛/调高市值上限
    这三类实质放宽都能绕过 confirm 直接生效, 也不进审计。"""
    base = json.loads(json.dumps(U.DEFAULT))
    base["tradable"]["whitelist_star_kc50"] = False
    assert U.save(tmp_path, base, actor="t")["status"] == "ok"

    cfg = json.loads(json.dumps(base))
    mutate(cfg)
    r = U.save(tmp_path, cfg, actor="t")
    assert r["status"] == "need_confirm", f"{expect} 是放宽, 必须二次确认"
    assert expect in r["widened"]
    assert U.save(tmp_path, cfg, actor="t", confirm=True)["status"] == "ok"


def test_narrowing_still_applies_without_confirm(tmp_path):
    """收窄必须免确认即时生效(风控动作不能被确认流程卡住)。"""
    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["boards"]["gem"] = False
    cfg["tradable"]["capital_gates"]["gem_min_capital"] = 10_000_000
    assert U.save(tmp_path, cfg, actor="t")["status"] == "ok"


def _cfg(capital: float, **kw):
    from app.backtest.intraday_engine import IntradayConfig
    return IntradayConfig(initial_capital=capital, max_positions=5, **kw)


def test_intraday_board_allowed_delegates_to_universe(tmp_path):
    """盘中 board_allowed 原来自成一套: ETF 无条件放行、无北交所判断、不读配置。"""
    from app.backtest.intraday_engine import board_allowed
    c = _cfg(1_000_000.0)
    assert board_allowed(MAIN, c, data_dir=tmp_path) is True
    for code in (BSE, STAR, ETF):
        assert board_allowed(code, c, data_dir=tmp_path) is False, f"{code} 本应被拒"


def test_intraday_honors_backend_capital_gate(tmp_path):
    """后台调高创业板门槛后, 盘中路径必须跟着变严(原来它根本不接受 data_dir)。"""
    from app.backtest.intraday_engine import board_allowed
    c = _cfg(1_000_000.0)
    assert board_allowed(GEM, c, data_dir=tmp_path) is True

    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["capital_gates"]["gem_min_capital"] = 2_000_000
    U.save(tmp_path, cfg, actor="t")
    assert board_allowed(GEM, c, data_dir=tmp_path) is False


def test_model_preference_can_only_narrow(tmp_path):
    """genome 的 allow_gem/allow_star 只能更严: 可回避允许的板块, 不能开启平台禁止的。"""
    from app.backtest.intraday_engine import board_allowed
    assert board_allowed(GEM, _cfg(1_000_000.0, allow_gem=False), data_dir=tmp_path) is False

    assert board_allowed(STAR, _cfg(1_000_000.0, allow_star=True), data_dir=tmp_path) is False


def test_kc50_whitelist_applies_in_live(tmp_path):
    """科创50白名单: 成分股放行, 非成分仍拒。"""
    from app.backtest.intraday_engine import board_allowed
    c = _cfg(1_000_000.0)
    assert board_allowed(STAR, c, data_dir=tmp_path, kc50={STAR}) is True
    assert board_allowed("688999", c, data_dir=tmp_path, kc50={STAR}) is False


def test_reason_is_actionable():
    """拒单原因要能直接展示给用户/落进决策流水, 不能只是布尔。"""
    ok, why = U.tradable_reason(BSE, capital=1_000_000.0)
    assert ok is False and "北交所" in why
    ok, why = U.tradable_reason(GEM, capital=30_000.0)
    assert ok is False and "创业板" in why and "200,000" in why
    assert U.tradable_reason(MAIN, capital=1_000_000.0) == (True, "")
