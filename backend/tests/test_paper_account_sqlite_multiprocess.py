from __future__ import annotations

import multiprocessing as mp
import os


def _buyer_worker(data_dir: str, account_id: str, tag: str, n_attempts: int,
                  barrier, result_queue) -> None:
    """在**独立子进程**里跑: 设置 sqlite 后端, 等其它进程就位, 并发买入。"""
    try:
        os.environ["DOC_STORE_BACKEND"] = "sqlite"
        from app.services.paper_account import PaperAccount

        barrier.wait()
        reported_ok: list[str] = []
        errors: list[str] = []
        for i in range(n_attempts):
            acc = PaperAccount(data_dir, initial_cash=10_000_000.0, account_id=account_id)
            sid = f"{tag}-{i}"
            try:
                r = acc.buy("600000", 10.0, 100, source_action_id=sid)
            except Exception as e:
                errors.append(f"{sid}: {e!r}")
                continue
            if r.get("status") == "ok":
                reported_ok.append(sid)
            elif r.get("status") != "ok":
                errors.append(f"{sid}: status={r.get('status')} reason={r.get('reason')}")
        result_queue.put(("ok", reported_ok, errors))
    except Exception as e:
        import traceback
        result_queue.put(("crash", str(e), traceback.format_exc()))


def test_two_real_processes_never_lose_a_reported_trade(tmp_path):
    """两个真实 OS 进程对同一账户各自并发买入, 每一笔被告知"成交了"的交易都必须
    真的出现在最终账本里(资金充裕, 不测"余额不够被拒", 只测"说成交了就真记上了")。
    """
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q1, q2 = ctx.Queue(), ctx.Queue()
    account_id = "model_race"
    n = 12

    p1 = ctx.Process(target=_buyer_worker,
                     args=(str(tmp_path), account_id, "p1", n, barrier, q1))
    p2 = ctx.Process(target=_buyer_worker,
                     args=(str(tmp_path), account_id, "p2", n, barrier, q2))
    p1.start()
    p2.start()

    def _collect(q, tag):
        try:
            kind, a, b = q.get(timeout=20)
        except Exception:
            raise AssertionError(f"{tag} 在20秒内没有任何结果(可能挂死或barrier没被两边同时到达)") from None
        assert kind == "ok", f"{tag} 子进程崩溃: {a}\n{b}"
        return a, b

    reported_p1, errors_p1 = _collect(q1, "p1")
    reported_p2, errors_p2 = _collect(q2, "p2")
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0

    reported_ok = set(reported_p1) | set(reported_p2)
    assert reported_ok, "两个进程一笔都没成交, 测试没有实际触发并发写入路径"

    os.environ["DOC_STORE_BACKEND"] = "sqlite"
    from app.services import doc_store
    payload, _rev = doc_store.sqlite_load(tmp_path, "paper_account", account_id)
    del os.environ["DOC_STORE_BACKEND"]
    assert payload is not None, "两个进程都写过, 账本不该是空的"

    ledger_ids = {t.get("source_action_id") for t in payload.get("trades", [])}
    missing = reported_ok - ledger_ids
    assert not missing, (
        "回归校验失败，请检查上方断言")


    extra = ledger_ids - reported_ok
    assert not extra, f"账本里有两个进程都没报告过的交易: {extra}"
