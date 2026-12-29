import json

import pytest

from app.services import universe as U


def test_default_equals_current_hardcoded():
    """默认配置必须与迁移前硬编码口径**完全等价**(首次启用行为零变化)。"""
    from app.services.bar_nn_server import allowed_universe
    from app.services.market_snapshot import is_a_share
    kc50 = {"688111"}
    samples = ["600000", "601398", "603501", "605009", "000001", "001979", "002594",
               "003816", "300750", "301003", "688111", "688999", "430047", "830799",
               "920000", "510300", "159915", "110059", "150001"]
    for code in samples:

        assert U.in_monitor(code) == is_a_share(code), f"监控口径不一致: {code}"

    for code in samples:
        if U.asset_type_of(code) != "stock":
            continue
        assert U.in_tradable(code, kc50=kc50) == allowed_universe(code, kc50), \
            f"可交易口径不一致: {code}"


    for non_stock in ("510300", "159915", "110059"):
        assert U.in_tradable(non_stock, kc50=kc50) is False
        assert allowed_universe(non_stock, kc50) is False


def test_board_and_asset_type():
    assert U.board_of("600000") == "sh_main"
    assert U.board_of("300750.SZ") == "gem"
    assert U.board_of("688111") == "star"
    assert U.board_of("920000") == "bse"
    assert U.board_of("510300") is None
    assert U.asset_type_of("600000") == "stock"
    assert U.asset_type_of("510300") == "etf"
    assert U.asset_type_of("110059") == "bond"


def test_capital_gates():

    kc50 = {"688111"}
    assert U.in_tradable("300750", capital=300_000) is True
    assert U.in_tradable("300750", capital=100_000) is False
    assert U.in_tradable("688111", capital=600_000, kc50=kc50) is True
    assert U.in_tradable("688111", capital=300_000, kc50=kc50) is False
    assert U.in_tradable("600000", capital=30_000) is True


def test_validate_subset_rule():
    """tradable ⊆ monitor 强校验。"""
    cfg = json.loads(json.dumps(U.DEFAULT))
    assert U.validate(cfg) == []
    cfg["monitor"]["boards"]["gem"] = False
    errs = U.validate(cfg)
    assert errs and "gem" in errs[0]
    cfg2 = json.loads(json.dumps(U.DEFAULT))
    cfg2["monitor"]["asset_types"]["stock"] = False
    assert any("股票" in e for e in U.validate(cfg2))


def test_save_widen_needs_confirm(tmp_path):
    """收窄即时; 放宽需二次确认; 保存后版本+审计。"""
    U._cache.update(cfg=None, mtime=0.0)

    narrow = json.loads(json.dumps(U.DEFAULT))
    narrow["monitor"]["boards"]["bse"] = False
    r = U.save(tmp_path, narrow, actor="tester")
    assert r["status"] == "ok" and r["version"] == 2
    assert U.in_monitor("830799", data_dir=tmp_path) is False

    widen = json.loads(json.dumps(narrow))
    widen["tradable"]["boards"]["star"] = True
    r2 = U.save(tmp_path, widen, actor="tester")
    assert r2["status"] == "need_confirm" and "tradable.boards.star" in r2["widened"]
    r3 = U.save(tmp_path, widen, actor="tester", confirm=True)
    assert r3["status"] == "ok"
    assert U.in_tradable("688999", data_dir=tmp_path) is True

    log = U.audit_log(tmp_path)
    assert len(log) == 2 and log[0]["by"] == "tester"


def test_corrupt_config_falls_back(tmp_path):
    """配置损坏 → 回落默认口径(fail-safe, 绝不因配置问题放开范围)。"""
    U._cache.update(cfg=None, mtime=0.0)
    (tmp_path / "universe.json").write_text("{坏的json", encoding="utf-8")
    assert U.in_monitor("600000", data_dir=tmp_path) is True
    assert U.in_tradable("688999", data_dir=tmp_path) is False
    assert U.in_tradable("830799", data_dir=tmp_path) is False


@pytest.fixture(autouse=True)
def _reset_cache():
    U._cache.update(cfg=None, mtime=0.0)
    yield
    U._cache.update(cfg=None, mtime=0.0)


def test_consumers_read_config(tmp_path):

    import json

    def _capital_gates(dd):
        gates = U.load(dd)["tradable"]["capital_gates"]
        return gates["gem_min_capital"], gates["star_min_capital"]

    def _max_float_mktcap(dd):
        return U.load(dd)["tradable"]["intraday_max_float_mktcap"]
    U._cache.update(cfg=None, mtime=0.0)
    assert _max_float_mktcap(tmp_path) == 8e10
    assert _capital_gates(tmp_path) == (200_000.0, 500_000.0)
    assert _capital_gates(None) == (200_000.0, 500_000.0)

    cfg = json.loads(json.dumps(U.DEFAULT))
    cfg["tradable"]["intraday_max_float_mktcap"] = 5e10
    cfg["tradable"]["capital_gates"] = {"gem_min_capital": 100_000,
                                        "star_min_capital": 300_000}

    assert U.save(tmp_path, cfg, actor="t")["status"] == "need_confirm"
    assert U.save(tmp_path, cfg, actor="t", confirm=True)["status"] == "ok"
    assert U.in_tradable("300750",data_dir=tmp_path,capital=150_000)
    assert _max_float_mktcap(tmp_path) == 5e10
    assert _capital_gates(tmp_path) == (100_000.0, 300_000.0)
    assert _capital_gates(None) == (200_000.0, 500_000.0)
    U._cache.update(cfg=None, mtime=0.0)
