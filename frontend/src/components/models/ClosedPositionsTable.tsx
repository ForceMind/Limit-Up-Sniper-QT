
import { Fragment, useState } from 'react'
import { DASH, money, money2, pnlClass, price } from '@/pages/models/shared'

export interface ClosedCycle {
  code: string
  name?: string
  entry_date: string
  exit_date: string
  exit_time?: string
  holding_days: number | null
  total_buy_amount: number
  total_sell_amount: number
  total_fee: number
  net_pnl: number
  trades?: { date: string; time?: string; side: string; price: number; qty: number; amount: number }[]
}

/** 完整周期统计(业绩页用) —— 与本表同一份数据, 不另算一套。 */
export function closedStats(items: ClosedCycle[]) {
  if (!items.length) return null
  const wins = items.filter(c => c.net_pnl > 0)
  const losses = items.filter(c => c.net_pnl < 0)
  const avgWin = wins.length ? wins.reduce((s, c) => s + c.net_pnl, 0) / wins.length : 0
  const avgLoss = losses.length ? losses.reduce((s, c) => s + c.net_pnl, 0) / losses.length : 0
  const holds = items.map(c => c.holding_days).filter((d): d is number => d != null)
  return {
    n: items.length,
    wins: wins.length,
    losses: losses.length,
    winRate: wins.length / items.length,
    plRatio: avgLoss !== 0 ? Math.abs(avgWin / avgLoss) : null,
    avgWin, avgLoss,
    /** 有 holding_days 的那部分的均值; 全为 null 时给 null(不用 0 冒充) */
    avgHold: holds.length ? holds.reduce((s, d) => s + d, 0) / holds.length : null,
    holdCoverage: `${holds.length}/${items.length}`,
    netSum: items.reduce((s, c) => s + c.net_pnl, 0),
  }
}

export function ClosedPositionsTable({ items, emptyHint }: { items: ClosedCycle[]; emptyHint?: string }) {
  const [open, setOpen] = useState<string | null>(null)
  if (!items.length) {
    return <div className="py-6 text-center text-xs text-secondary">
      {emptyHint || '暂无已清仓记录(需要一只票完整走完买入→全部卖出)'}
    </div>
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-secondary">
          <tr className="border-b border-border/40">
            <th className="py-1 text-left">证券</th>
            <th className="text-left">建仓</th>
            <th className="text-left">清仓</th>
            <th className="text-right">持有</th>

            <th className="text-right max-md:hidden">买入额</th>
            <th className="text-right max-md:hidden">卖出额</th>
            <th className="text-right max-md:hidden">费用</th>
            <th className="text-right">净盈亏</th>
          </tr>
        </thead>
        <tbody>
          {items.map(c => {
            const key = `${c.code}-${c.exit_date}-${c.exit_time ?? ''}`
            return (
              <Fragment key={key}>
                <tr onClick={() => setOpen(open === key ? null : key)}
                  className="cursor-pointer border-t border-border/30 hover:bg-base/60">
                  <td className="py-1">
                    {c.name || c.code} <span className="font-mono text-secondary">{c.code}</span>
                  </td>
                  <td className="font-mono text-secondary">{c.entry_date}</td>
                  <td className="font-mono text-secondary">{c.exit_date}</td>
                  {/* holding_days 可能是 null(历史脏日期算不出交易日) */}
                  <td className="text-right text-secondary">
                    {c.holding_days != null ? `${c.holding_days} 日`
                      : <span className="cursor-help" title="该周期的持有天数算不出(历史记录日期不完整) — 不用 0 冒充">{DASH}</span>}
                  </td>
                  <td className="text-right font-mono text-secondary max-md:hidden">{money(c.total_buy_amount)}</td>
                  <td className="text-right font-mono text-secondary max-md:hidden">{money(c.total_sell_amount)}</td>
                  <td className="text-right font-mono text-muted max-md:hidden">{money(c.total_fee)}</td>
                  <td className={`text-right font-mono ${pnlClass(c.net_pnl)}`}>
                    {c.net_pnl > 0 ? '+' : ''}{money(c.net_pnl)}
                    {/* 收益率 = 净盈亏/买入总额(成本口径)。独立一行: inline 会把列撑宽, 手机更挤 */}
                    {c.total_buy_amount > 0 && (
                      <div className="text-[10px] leading-tight">
                        {c.net_pnl > 0 ? '+' : ''}{(c.net_pnl / c.total_buy_amount * 100).toFixed(2)}%
                      </div>
                    )}
                  </td>
                </tr>
                {open === key && (
                  <tr className="bg-base/40">
                    <td colSpan={8} className="px-3 py-1.5">
                      <div className="mb-1 text-[11px] text-secondary">每一天的成交({(c.trades ?? []).length} 笔)</div>
                      {(c.trades ?? []).map((t, j) => (
                        <div key={j} className="flex items-center gap-3 py-0.5 text-[11px]">
                          <span className={t.side === 'BUY' ? 'text-bull' : 'text-bear'}>
                            {t.side === 'BUY' ? '买入' : '卖出'}</span>
                          <span className="font-mono text-secondary">{t.date} {t.time || DASH}</span>
                          <span className="font-mono">{price(t.price)} × {money(t.qty)}</span>
                          <span className="ml-auto font-mono text-secondary">{money2(t.amount)}</span>
                        </div>
                      ))}
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
