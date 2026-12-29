'frontend 用户 token 滑动续期回归测试'
from __future__ import annotations

import time


def test_verify_token_sliding_refresh(tmp_path):
    from app.services import frontend_users as fu
    r = fu.register(tmp_path, "diffuser", "pw123456")
    assert r["status"] == "ok"
    token = r["token"]


    data = fu._load(tmp_path)
    data["tokens"][token]["ts"] = time.time() - 2 * 86400
    fu._save(tmp_path, data)

    assert fu.verify_token(tmp_path, token) == "diffuser"

    refreshed = fu._load(tmp_path)["tokens"][token]["ts"]
    assert time.time() - float(refreshed) < 60, "verify_token 应滑动续期刷新 ts"


def test_verify_token_absolute_expiry(tmp_path):
    from app.services import frontend_users as fu
    r = fu.register(tmp_path, "diffuser2", "pw123456")
    token = r["token"]
    data = fu._load(tmp_path)
    data["tokens"][token]["ts"] = time.time() - 8 * 86400
    fu._save(tmp_path, data)
    assert fu.verify_token(tmp_path, token) is None
