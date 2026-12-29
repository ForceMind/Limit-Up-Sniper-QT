/**
 * 资金曲线(跟踪以来的累计已实现盈亏)。
 *
 * 算法**逐条复刻**移动端 backend/user_frontend/index.html 的 `equityPoints`
 * 计算属性, 不另起一套口径 —— 同一个账户在手机和 PC 上必须画出同一条线
 * (本仓铁律7"同一套契约"在展示层的等价物)。复刻的三条规则:
 *
 *   1. 数据源是 trading_account.history_deals, 后端按**时间倒序**发, 这里 reverse
 *      成正序再累加。
 *   2. 跳过 excluded_from_stats=true 的记录 —— 那是停牌误卖冲正的配对记录
 *      (单一真源 backend/app/services/trade_reversal.py, 后端已在成交上打好标记)。
 *      跳过的记录既不累加也不产生数据点, 表现得如同这笔交易从未发生; 原始记录
 *      本身不受影响, 仍留在成交列表里供审计。前端**不重新发明**这个判断。
 *   3. 首点固定是 {t:'起点', v:0}, 所以 n 笔有效成交会画出 n+1 个点。
 *
 * 唯一的桌面端差异: 移动端在这里顺手调 `shortTime()` 把时间截短成显示用字符串,
 * 这里保留原始 date/time 交给图层格式化 —— 计算属性不该决定展示格式。
 */

export interface EquityPoint {
  /** 该点的成交时刻。首点是哨兵值 '起点', 没有对应成交。 */
  label: string
  /** 累计已实现盈亏(元), 分位四舍五入, 与移动端一致 */
  value: number
}

interface DealLike {
  date?: string
  time?: string
  realized_pnl?: number
  excluded_from_stats?: boolean
}

/** 与移动端 shortTime 同口径: 有 time 显示 MM-DD HH:MM, 只有日期就显示日期。 */
function pointLabel(d: DealLike): string {
  const date = String(d.date || '')
  const time = String(d.time || '')
  if (time) return (date ? date.slice(5) + ' ' : '') + time.slice(0, 5)
  return date || '—'
}

export function equityPoints(historyDeals: readonly DealLike[] | undefined | null): EquityPoint[] {
  const deals = (historyDeals ?? []).slice().reverse()
  let cum = 0
  const pts: EquityPoint[] = [{ label: '起点', value: 0 }]
  for (const d of deals) {
    if (d.excluded_from_stats) continue
    cum += Number(d.realized_pnl || 0)
    pts.push({ label: pointLabel(d), value: Math.round(cum * 100) / 100 })
  }
  return pts
}
