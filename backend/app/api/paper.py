"""模拟盘账户 API — 前端展示买卖数据 + 持仓盈亏(产品前端优先原则)。"""
from __future__ import annotations

import re

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

from app.services.paper_account import PaperAccount

router = APIRouter(prefix="/api/paper", tags=["paper"])

_CODE_RE = re.compile(r"^[0-9]{6}(\.(SZ|SH|BJ))?$")


class _OrderBase(BaseModel):
    # price 正有限数(拒 inf/nan); code 白名单(去空转大写); 服务层 validate_order 再复核
    code: str
    price: float = Field(gt=0, allow_inf_nan=False)
    name: str = ""

    @field_validator("code")
    @classmethod
    def _norm_code(cls, v: str) -> str:
        c = str(v).strip().upper()
        if not _CODE_RE.match(c):
            raise ValueError("证券代码非法(须6位数字, 可带.SZ/.SH/.BJ)")
        return c


class BuyReq(_OrderBase):
    # 买入: 正整数且 100 的整数倍(A股最小交易单位)
    qty: int = Field(gt=0, multiple_of=100)


class SellReq(_OrderBase):
    # 卖出: 正整数, 不强制整百(允许卖零股/遗留持仓); 不得超可用量由服务层校验
    qty: int = Field(gt=0)


def _acc(request: Request) -> PaperAccount:
    return PaperAccount(request.app.state.repo.store.data_dir)


def _last_prices(request: Request, codes: list[str]) -> dict[str, float]:

    from app.services.price_lookup import last_close_prices
    return last_close_prices(request.app.state.repo, codes)


@router.get("/account")
def account(request: Request):
    """账户快照: 现金/持仓盈亏/总资产/近期买卖。"""
    acc = _acc(request)
    acc.settle_t1()  # 取快照前先做 T+1 结算
    codes = list(acc.state["positions"].keys())
    return acc.snapshot(_last_prices(request, codes))


@router.post("/buy")
def buy(request: Request, req: BuyReq):
    return _acc(request).buy(req.code, req.price, req.qty, req.name)


@router.post("/sell")
def sell(request: Request, req: SellReq):
    return _acc(request).sell(req.code, req.price, req.qty)


@router.post("/reset")
def reset(request: Request):
    '重置默认手动模拟盘账户(清空测试买卖/持仓, 回到初始资金)'
    return _acc(request).reset()


@router.post("/smoke_test")
def smoke_test(request: Request):

    import uuid

    acc_id = "smoke_" + uuid.uuid4().hex[:12]
    # admission=False: 自检故意用 9xxxxx 假代码(保证从未交易过), 不属于任何板块, 会被
    # 统一可交易范围拒单。自检验的是账户机制(扣钱/T+1/隔离), 不是范围策略。
    acc = PaperAccount(request.app.state.repo.store.data_dir, account_id=acc_id,
                       admission=False)
    checks: dict[str, bool] = {}
    try:
        # 全新代码(9xxxxx, 从未交易): 当日买入后无可用股, 同日卖出必被 T+1 拒
        code = f"9{uuid.uuid4().int % 100000:05d}"
        checks["buy"] = acc.buy(code, 10.00, 100, "SMOKE").get("status") == "ok"
        checks["t1_reject_same_day"] = acc.sell(code, 10.00, 100).get("status") != "ok"
    finally:
        acc.destroy()   # 一次性账户跑完即焚, 默认账户全程零影响
    status = "ok" if checks and all(checks.values()) else "fail"
    return {"status": status, "account_id": acc_id, "checks": checks}
