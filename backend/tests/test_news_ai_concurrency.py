from __future__ import annotations

import threading

from app.services import news_ai
from app.services.news_ai import persist_analysis


def _rec(i: int) -> dict:
    return {"news_id": f"n{i}", "title": f"标题{i}", "codes": ["600000"],
            "names": ["浦发银行"], "sentiment": "利好", "category": "行业动态",
            "score": 5.0, "reason": "测试"}


def test_concurrent_persist_does_not_lose_records(tmp_path):
    """20 线程各写 5 条, 必须 100 条全在 —— 无锁时后写会覆盖先写。"""
    errs = []

    def worker(base: int):
        try:
            persist_analysis(tmp_path, [_rec(base * 5 + k) for k in range(5)])
        except Exception as e:
            errs.append(e)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert not errs, f"并发写抛异常: {errs[:3]}"
    df = news_ai.load_analysis(tmp_path)
    got = set(df["news_id"].to_list())
    missing = {f"n{i}" for i in range(100)} - got
    assert not missing, f"丢失 {len(missing)} 条分析结果(并发覆盖): {sorted(missing)[:8]}"


def test_no_tmp_leftover(tmp_path):
    """临时文件必须清理干净, 且不能是会互踩的固定名。"""
    persist_analysis(tmp_path, [_rec(1)])
    leftovers = list((tmp_path / "news").glob("*.tmp"))
    assert not leftovers, f"残留临时文件: {leftovers}"


def test_backlog_job_not_skipping_whole_session():
    'backlog 不应再对整个交易时段无条件 return'
    import inspect

    from app.jobs import daily_pipeline
    src = inspect.getsource(daily_pipeline)
    assert "9 <= now.hour < 16" not in src, "仍在整段跳过交易时段, 收盘后新闻要等到16:15"
    assert 'CronTrigger(minute="*/15"' in src, "backlog 频率应为每15分钟"
