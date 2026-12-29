'**已存下来**的非法时间戳读取时要归一'
from __future__ import annotations

from datetime import datetime

import pytest

from app.services.pipeline_jobs import _summary, _utc_now, normalize_ts


def test_utc_now_is_parseable():
    """产出侧: 末尾只带一个 Z, 且能被 fromisoformat 解析。"""
    s = _utc_now()
    assert s.endswith("Z")
    assert "+00:00" not in s
    datetime.fromisoformat(s.replace("Z", "+00:00"))


@pytest.mark.parametrize("bad, good", [
    ("2026-07-31T08:34:08+00:00Z", "2026-07-31T08:34:08Z"),
    ("2026-07-31T08:34:08+0000Z", "2026-07-31T08:34:08Z"),
])
def test_legacy_double_suffix_repaired(bad, good):

    assert normalize_ts(bad) == good
    datetime.fromisoformat(normalize_ts(bad).replace("Z", "+00:00"))


@pytest.mark.parametrize("ok", [
    "2026-07-31T08:34:08Z",
    "2026-07-31T08:34:08+00:00",
    "2026-07-31T16:34:08+08:00",
])
def test_already_valid_untouched(ok):
    """本来就合法的不能被改坏。"""
    assert normalize_ts(ok) == ok


@pytest.mark.parametrize("junk", [None, "", "   ", "not-a-time", "2026-13-99T99:99:99Z"])
def test_unrepairable_returns_none(junk):
    """修不好返回 None —— 让前端显示占位符, **绝不能把 NaN 渲染给用户**。"""
    assert normalize_ts(junk) is None


def test_summary_normalizes_all_three_timestamps():
    """`_summary` 是对外序列化的唯一出口, 三个时间戳都要归一。"""
    j = {
        "id": "x", "status": "succeeded", "stage": "done", "progress": 100,
        "started_at": "2026-07-31T08:00:00+00:00Z",
        "finished_at": "2026-07-31T08:34:08+00:00Z",
        "updated_at": "garbage",
        "duration_s": 1.0, "result": {}, "error": None,
    }
    out = _summary(j)
    assert out["started_at"] == "2026-07-31T08:00:00Z"
    assert out["finished_at"] == "2026-07-31T08:34:08Z"
    assert out["updated_at"] is None
    for k in ("started_at", "finished_at"):
        datetime.fromisoformat(out[k].replace("Z", "+00:00"))


def test_no_new_illegal_concat_in_backend():
    """棘轮: 全库不许再出现 `isoformat(...) + "Z"` 这种拼法。"""
    import re
    from pathlib import Path
    app = Path(__file__).resolve().parent.parent / "app"
    pat = re.compile(r'isoformat\([^)]*\)\s*\+\s*["\']Z["\']')
    bad = []
    for p in app.rglob("*.py"):
        for ln in p.read_text(encoding="utf-8").splitlines():


            code = ln.split("#", 1)[0]
            if code.lstrip().startswith(("'", '"', "*", "⚠")):
                continue
            if pat.search(code):
                bad.append(f"{p.relative_to(app)}: {ln.strip()[:60]}")
                break
    assert not bad, (f"这些文件又拼出了非法时间戳: {bad}; "
                     "isoformat() 已带 +00:00, 再拼 Z 就同时有偏移和 Z, 浏览器解析失败。"
                     "请用 pipeline_jobs._utc_now()。")


def test_last_finished_normalizes(monkeypatch):
    """`/api/data` 的 last_*_run 也要归一(它直接取 job 的 finished_at)。"""
    from app.api import data as data_api

    class FakeStore:
        def list_recent(self, limit=50):
            return [{"status": "succeeded", "finished_at": "2026-07-06T05:48:00+00:00Z",
                     "result": {"instruments_rows": 5000}}]

    monkeypatch.setattr("app.services.pipeline_jobs.job_store", FakeStore())
    data_api._dc.last_finished = None
    assert data_api._last_finished("instruments") == "2026-07-06T05:48:00Z"
