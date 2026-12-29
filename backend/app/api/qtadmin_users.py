'用户列表的跟随账户信息组装'
from __future__ import annotations

from typing import Any

from fastapi import Request


def attach_follow_and_account(
    request: Request, dd, items: list[dict[str, Any]], follows: dict[str, Any],
) -> None:
    '原地给 `items` 里每条用户记录补 `following_model` / `followed_at` / `account` 三个字段'
    from app.api.compat import _last_prices
    from app.services.paper_account import PaperAccount

    accounts: dict[str, PaperAccount] = {}
    codes: set[str] = set()
    for u in items:
        info = follows.get(u["username"])
        if not info:
            continue
        try:
            acc = PaperAccount(dd, account_id=info.get("account_id", ""))
            accounts[u["username"]] = acc
            codes.update(acc.state.get("positions", {}).keys())
        except Exception:
            continue
    lp = _last_prices(request, sorted(codes)) if codes else {}

    for u in items:
        info = follows.get(u["username"])
        u["following_model"] = info.get("model_id", "") if info else ""
        u["followed_at"] = info.get("followed_at", "") if info else ""
        acc = accounts.get(u["username"])
        if acc is None:
            u["account"] = None
            continue
        try:
            snap = acc.snapshot(lp)
            u["account"] = {
                "total_asset": snap.get("total_asset", 0),
                "cash": snap.get("cash", 0),
                "positions": len(snap.get("positions", [])),
                "total_pnl": snap.get("total_pnl", 0),
            }
        except Exception:
            u["account"] = None
