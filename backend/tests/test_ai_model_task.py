from __future__ import annotations

from app.api.remote.tasks.diag import ai_model as ai_model_task


class _Ctx:
    task = "ai_model"

    def __init__(self, dd, body=None):
        self.dd = str(dd)
        self.body = body or {}


def _isolate(monkeypatch, tmp_path):
    from app import secrets_store
    monkeypatch.setattr(secrets_store, "_path", lambda: tmp_path / "secrets.json")


def test_no_model_reads_current_config_without_writing(tmp_path, monkeypatch):
    from app import secrets_store
    _isolate(monkeypatch, tmp_path)
    secrets_store.save({"ai_model": "deepseek-v4-flash"})

    r = ai_model_task(_Ctx(tmp_path))
    assert r["updated"] is False
    assert r["model"] == "deepseek-v4-flash"
    assert secrets_store.load()["ai_model"] == "deepseek-v4-flash", "只读不该改动持久化状态"


def test_write_persists_new_model_name(tmp_path, monkeypatch):
    from app import secrets_store
    _isolate(monkeypatch, tmp_path)
    secrets_store.save({"ai_model": "deepseek-v4-flash"})

    r = ai_model_task(_Ctx(tmp_path, {"model": "deepseek-V4.1-flash-expires-on-0910"}))
    assert r["updated"] is True
    assert r["model"] == "deepseek-V4.1-flash-expires-on-0910"

    assert secrets_store.load()["ai_model"] == "deepseek-V4.1-flash-expires-on-0910"


def test_whitespace_only_model_is_treated_as_no_write(tmp_path, monkeypatch):
    from app import secrets_store
    _isolate(monkeypatch, tmp_path)
    secrets_store.save({"ai_model": "deepseek-v4-flash"})

    r = ai_model_task(_Ctx(tmp_path, {"model": "   "}))
    assert r["updated"] is False, "全空白不该被当成一次有效写入"
    assert secrets_store.load()["ai_model"] == "deepseek-v4-flash", "空白输入不该动原有配置"


def test_write_does_not_clobber_other_secrets_fields(tmp_path, monkeypatch):
    from app import secrets_store
    _isolate(monkeypatch, tmp_path)
    secrets_store.save({"ai_model": "deepseek-v4-flash", "ai_api_key": "sk-existing"})

    ai_model_task(_Ctx(tmp_path, {"model": "deepseek-V4.1-flash-expires-on-0910"}))

    current = secrets_store.load()
    assert current["ai_model"] == "deepseek-V4.1-flash-expires-on-0910"
    assert current["ai_api_key"] == "sk-existing", (
        "只该改 ai_model 一个字段, 其它已存在的密钥字段不该被这次写入带没")
