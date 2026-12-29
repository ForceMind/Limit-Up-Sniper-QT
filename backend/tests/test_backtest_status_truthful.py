from __future__ import annotations

from app.api import backtest as backtest_api


def test_status_reports_unavailable_when_vbt_missing(monkeypatch):
    monkeypatch.setattr("app.services.backtest.is_available", lambda: False)
    monkeypatch.setattr("app.services.backtest._vbt_unavailable_reason",
                        "vectorbt 未安装 — `uv sync --extra backtest`", raising=False)
    out = backtest_api.status()
    assert out["available"] is False, "vectorbt 缺失时仍谎报可用"
    assert "vectorbt" in out["reason"], f"没给出可操作的原因: {out['reason']!r}"


def test_status_reports_available_when_vbt_present(monkeypatch):
    monkeypatch.setattr("app.services.backtest.is_available", lambda: True)
    out = backtest_api.status()
    assert out["available"] is True
    assert out["reason"] == "", "可用时不该带原因"


def test_status_tracks_real_probe_not_a_constant():
    """反写死: 真实探测结果与接口上报必须一致(不许再回到常量 True)。"""
    from app.services.backtest import is_available
    assert backtest_api.status()["available"] is is_available()
