from __future__ import annotations

import time


def test_security_guard_cleans_stale_err_hits(tmp_path):
    from app.services import security_guard as sg
    sg._err_hits.clear()

    sg._err_hits["1.2.3.4"].append(time.time() - 100)

    sg._note_count = 499
    sg.note_error_response(str(tmp_path), "5.6.7.8", 404)
    assert "1.2.3.4" not in sg._err_hits, "过期IP条目应被清理(防内存泄漏)"
    sg._err_hits.clear()


def test_paper_account_atomic_save(tmp_path):
    from app.services.paper_account import PaperAccount
    acc = PaperAccount(str(tmp_path), initial_cash=100000.0, account_id="t")
    r = acc.buy("000001", 10.0, 100, as_of="2026-07-08", allow_history=True)
    assert r["status"] == "ok"

    acc2 = PaperAccount(str(tmp_path), account_id="t")
    assert acc2.state["positions"]["000001"]["qty"] == 100

    assert not (tmp_path / "paper" / "t.json.tmp").exists()


def test_preferences_atomic_save(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    from app.services import preferences
    preferences.save({"k": "v"})
    assert preferences.load().get("k") == "v"
    assert not (tmp_path / "user_data" / "preferences.json.tmp").exists()


def test_paper_account_stamp_duty_aligns_backtest():

    from app.backtest.execution import BROKER_FEES
    from app.services.paper_account import STAMP_DUTY, fee_detail
    assert STAMP_DUTY == 0.0005, "模拟盘印花税应为万5(与回测口径一致)"
    assert BROKER_FEES["stamp_duty_rate"] == STAMP_DUTY, "模拟盘与回测印花税率必须一致"


    d = fee_detail("SELL", 100000.0)
    assert (d["commission"], d["stamp"], d["transfer"]) == (25.0, 50.0, 1.0)
    assert d["commission"] + d["stamp"] + d["transfer"] == 76.0


def test_atomic_write_text(tmp_path):
    """原子写: 写入成功且不留 .tmp 残留。"""
    from app.services.atomic_io import atomic_write_text
    p = tmp_path / "sub" / "x.json"
    atomic_write_text(p, '{"a": 1}')
    assert p.read_text(encoding="utf-8") == '{"a": 1}'
    assert not (tmp_path / "sub" / "x.json.tmp").exists()


def test_banned_ips_atomic_save(tmp_path):
    """banned_ips.json 原子写: 保存后可加载, 无 .tmp 残留。"""
    from app.services import security_guard as sg
    sg._save_banned(str(tmp_path), {"9.9.9.9": {"reason": "test"}})
    assert "9.9.9.9" in sg.load_banned(str(tmp_path))
    assert not (tmp_path / "banned_ips.json.tmp").exists()
