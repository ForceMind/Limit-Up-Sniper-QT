"""跟随关系和投递游标统一通过 save_follows 写入文件和影子表。

验证跟随、取关和推进游标都能保持两份存储一致。
"""
from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

ALLOWED = {"services/model_runner.py"}


def _sources():
    for p in sorted(APP.rglob("*.py")):
        yield p, p.read_text(encoding="utf-8")


def test_no_direct_follows_json_write_outside_save_follows():
    """除 model_runner 外, 任何模块都不许自己拼 follows.json 的写入。"""
    offenders = []
    for p, src in _sources():
        rel = p.relative_to(APP).as_posix()
        if rel in ALLOWED:
            continue
        if "_follows_path" in src and "atomic_write_text" in src:
            offenders.append(rel)
    assert not offenders, (
        f"这些模块自己写了 follows.json: {offenders}。"
        "必须改调 model_runner.save_follows —— 直写会漏掉影子双写, "
        "导致一致性巡检永不匹配、切读开不了(2026-07-30 真出过)。")


def test_model_runner_writes_follows_only_inside_save_follows():
    """model_runner 内部也只准 save_follows 一处落盘。"""
    src = (APP / "services" / "model_runner.py").read_text(encoding="utf-8")

    hits = re.findall(r"atomic_write_text\(\s*_follows_path", src)
    assert len(hits) == 1, (
        f"model_runner 里有 {len(hits)} 处直写 follows.json, 应当只有 save_follows 一处")


def _shadow_rows(data_dir) -> dict:
    '直查影子库的 follows 表'
    from app.services.control_store import get_conn
    c = get_conn(data_dir)
    assert c is not None, "影子库连不上"
    return {r[0]: (r[1], r[2]) for r in c.execute(
        "SELECT username, model_id, consumed_ledger_idx FROM follows").fetchall()}


def test_save_follows_does_both_write_and_shadow(tmp_path):
    """行为层面: 调一次 save_follows, 文件与影子库都要更新。"""
    import json

    from app.services.model_runner import load_follows, save_follows

    data = {"u1": {"model_id": "m_x", "account_id": "user_u1_m_x",
                   "start_ledger_idx": 0, "consumed_ledger_idx": 7}}
    save_follows(tmp_path, data)


    assert json.loads((tmp_path / "follows.json").read_text(encoding="utf-8")) == data
    assert load_follows(tmp_path) == data

    rows = _shadow_rows(tmp_path)
    assert "u1" in rows, "影子库没被写 —— save_follows 的双写没生效"
    assert rows["u1"] == ("m_x", 7)


def test_consumed_cursor_advance_keeps_shadow_in_sync(tmp_path):
    """复现原 bug 的形状: 推进游标后再存, 影子必须跟上(不再是 40 vs 37)。"""
    from app.services.model_runner import save_follows

    data = {"u1": {"model_id": "m_x", "account_id": "a", "consumed_ledger_idx": 37}}
    save_follows(tmp_path, data)
    assert _shadow_rows(tmp_path)["u1"][1] == 37
    data["u1"]["consumed_ledger_idx"] = 40
    save_follows(tmp_path, data)
    assert _shadow_rows(tmp_path)["u1"][1] == 40, "游标推进后影子库仍是旧值"
