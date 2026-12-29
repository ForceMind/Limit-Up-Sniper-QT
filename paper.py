"""Local paper trading. Illustrative fees only."""
import math
import re
from datetime import date

COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_DUTY = 0.0005
TRANSFER_FEE = 0.00001
IMPACT_COST_RATE = 0.0
_CODE_RE = re.compile(r"^[0-9]{6}(\.(SZ|SH|BJ))?$")

def fee_detail(side: str, amount: float) -> dict[str, float]:
    """费用构成明细 —— 让用户看得见真实交易摩擦, 而不是一个笼统的 fee 数字。"""
    commission = max(MIN_COMMISSION, amount * COMMISSION_RATE)
    stamp = amount * STAMP_DUTY if side == "SELL" else 0.0
    transfer = amount * TRANSFER_FEE
    impact = amount * IMPACT_COST_RATE
    return {
        "commission": round(commission, 2),      # 佣金
        "stamp": round(stamp, 2),                # 印花税(仅卖出)
        "transfer": round(transfer, 2),          # 过户费
        "impact": round(impact, 2),              # 预估冲击成本(估算值, 非实际扣费)
        "total": round(commission + stamp + transfer + impact, 2),
    }

def validate_order(code: str, price: float, qty: int, side: str) -> tuple[bool, str, str]:
    """服务层输入校验(与 API 层 Pydantic 双重把关): 防负数量/非有限价/注入代码。

    返回 (ok, 错误原因, 规整后的code)。买入强制100整数倍; 卖出允许零股/遗留持仓。
    """
    c = str(code).strip().upper()
    if not _CODE_RE.match(c):
        return False, "证券代码非法", c
    if not isinstance(price, (int, float)) or isinstance(price, bool) \
            or not math.isfinite(float(price)) or price <= 0:
        return False, "价格必须为正有限数", c
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        return False, "数量必须为正整数", c
    if side == "BUY" and qty % 100 != 0:
        return False, "买入数量必须为 100 的整数倍", c
    return True, "", c


class PaperAccount:
    def __init__(self, today=date.today):
        self.today = today
        self.cash = 1_000_000.0
        self.positions = {}
        self.trades = []

    def available(self, code):
        return self.positions[code]['qty'] - sum(
            t['qty'] for t in self.trades if t['code'] == code
            and t['date'] == self.today().isoformat() and t['side'] == 'BUY')

    def order(self, side, code, price, qty):
        if side not in ('BUY', 'SELL') or not isinstance(code, str):
            raise ValueError('订单格式错误')
        ok, reason, code = validate_order(code, price, qty, side)
        if not ok or price > 1_000_000 or qty > 100_000_000 or round(price, 2) != price:
            raise ValueError(reason or '价格最多两位小数，或订单超过模拟上限')
        amount = round(price * qty, 2)
        fee = fee_detail(side, amount)['total']
        p = self.positions.get(code, {'qty': 0, 'cost_price': 0})
        if side == 'BUY':
            total = round(amount + fee, 2)
            if total > self.cash:
                raise ValueError('可用资金不足')
            p['cost_price'] = (p['cost_price'] * p['qty'] + total) / (p['qty'] + qty)
            p['qty'] += qty
            self.cash = round(self.cash - total, 2)
        else:
            if qty > p['qty'] or qty > self.available(code):
                raise ValueError('可卖数量不足')
            if self.cash + amount < fee:
                raise ValueError('可用资金不足以支付费用')
            p['qty'] -= qty
            self.cash = round(self.cash + amount - fee, 2)
        if p['qty']:
            self.positions[code] = dict(p, code=code, last_price=price)
        else:
            del self.positions[code]
        self.trades.append(dict(side=side, code=code, price=price, qty=qty,
                                fee=fee, date=self.today().isoformat()))
        return {'status': 'ok'}

    def snapshot(self):
        rows = []
        for code, p in self.positions.items():
            value = round(p['qty'] * p['last_price'], 2)
            cost = p['qty'] * p['cost_price']
            rows.append(dict(p, available_qty=self.available(code), market_value=value,
                             pnl=round(value - cost, 2), pnl_pct=100 * (value / cost - 1)))
        market = round(sum(p['market_value'] for p in rows), 2)
        asset = round(self.cash + market, 2)
        pnl = round(asset - 1_000_000, 2)
        return dict(cash=self.cash, total_asset=asset, market_value=market,
                    total_pnl=pnl, total_pnl_pct=pnl / 10000, positions=rows,
                    recent_trades=self.trades[:-51:-1])
