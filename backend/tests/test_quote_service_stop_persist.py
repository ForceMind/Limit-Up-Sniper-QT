'行情服务 stop()/disable() 持久化语义回归测试'
from __future__ import annotations


def test_stop_does_not_persist_disabled(tmp_path, monkeypatch):

    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.services import preferences
    from app.services.quote_service import QuoteService


    preferences.save({"realtime_quotes_enabled": True})
    assert preferences.get_realtime_quotes_enabled() is True

    qs = QuoteService()


    qs.stop()
    assert preferences.get_realtime_quotes_enabled() is True, (
        "stop() 不能持久化 False, 否则每次部署都会关掉用户的实时行情"
    )


def test_disable_persists_disabled(tmp_path, monkeypatch):
    """用户主动 disable() 才把开关持久化成关。"""
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    from app.services import preferences
    from app.services.quote_service import QuoteService

    preferences.save({"realtime_quotes_enabled": True})
    qs = QuoteService()

    qs.disable()
    assert preferences.get_realtime_quotes_enabled() is False
