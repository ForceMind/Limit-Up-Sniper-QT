"""用户可读的盘中决策审计。"""
from __future__ import annotations

from types import SimpleNamespace

from app.services.decision_log import read_decisions
from app.services.intraday_signal import _log_dec, _reason_cn


def test_known_codes_translate_to_chinese():
    for raw, cn in [
        ("off_hours", "非盘中时段"),
        ("board_permission", "板块权限不允许"),
        ("no_data", "行情数据缺失"),
        ("no_bar", "入场K线未走完"),
        ("factor_filter", "策略筛选条件未通过"),
        ("limit_board", "已涨停不可买入"),
        ("no_prev_close", "缺少前一交易日收盘价"),
        ("bad_price", "价格异常"),
        ("gbdt_below_threshold", "模型打分低于阈值"),
    ]:
        assert _reason_cn(raw) == cn


def test_empty_reason_passthrough():
    assert _reason_cn("") == ""


def test_unmapped_code_falls_back_but_warns(caplog):
    import logging
    with caplog.at_level(logging.WARNING, logger="app.services.intraday_signal"):
        out = _reason_cn("some_brand_new_code")
    assert out == "some_brand_new_code"
    assert any("some_brand_new_code" in r.message for r in caplog.records), \
        "未收录的原因码必须打 warning, 否则英文码会悄悄溜回决策流水没人发现"


def test_log_dec_writes_chinese_reason_not_raw_code(tmp_path):
    """端到端: 拒绝记录落盘后, decision_log.jsonl 里的 reason 不能是英文控制码。"""
    m = SimpleNamespace(id="m_test", name="测试模型",
                        genome=SimpleNamespace(params={}))
    dec = {"ok": False, "reason": "board_permission"}
    _log_dec(str(tmp_path), m, "688375", {"ts": "2026-01-05T10:00:00", "title": "合成信号"},
             dec, cfg=None, is_gbdt=True, decision="rejected")

    rows = read_decisions(str(tmp_path))["items"]
    assert len(rows) == 1
    assert rows[0]["reason"] == "板块权限不允许"
    assert "board_permission" not in rows[0]["reason"]
