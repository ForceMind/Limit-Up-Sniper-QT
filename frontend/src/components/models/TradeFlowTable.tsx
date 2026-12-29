/**
 * 成交流水(按日分组 + 日小计)。模型详情「交割」与交易页「成交流水」共用一份。
 *
 * 两个数据源都接: `/actions`(委托记录, 无费用)与 `/trades`(账本成交, 带 fee /
 * fee_detail / realized_pnl)。费用与已实现盈亏两列**按数据里有没有决定显不显示** ——
 * 用 /actions 的调用方不会凭空多出两个空列, 用 /trades 的不会丢掉费用。
 * 日小计的金额 = Σ(成交价 × 数量), 与账本 `amount` 同一个公式, 不含费用。
 */
import { Fragment } from 'react'
import { DASH, SecurityName, money, money2, pnlClass, price, signMoney2 } from '@/pages/models/shared'

export interface FlowItem {
  date: string
  time?: string
  side: string
  code: string
  name?: string
  price: number
  qty: number
  reason?: string
  modelId?: string
  modelName?: string
  /** 以下三项只有 /trades 才有(账本成交), /actions 不带 */
  fee?: number
  /** 佣金/印花税/过户费/冲击成本; 账本没记就是 null, 不补 0 */
  fee_detail?: Record<string, number> | null
  /** 卖出记录才有 */
  realized_pnl?: number | null
}

/** 费用拆分的中文名(账本键名 → 展示) */
const FEE_CN: Record<string, string> = {
  commission: '佣金', stamp: '印花税', transfer: '过户费', impact: '冲击成本',
  stamp_duty: '印花税', transfer_fee: '过户费', slippage: '冲击成本',
}

// /trades(账本成交)早就接上了, 原文案还写着"阶段 2 接入 /trades 后补上" —— 既是
// 内部路线图术语外露, 说的事也已经过期(费用/已实现盈亏两列现在有数据就会显示)。
const AMOUNT_HINT = '金额 = 成交价 × 数量(与账本 amount 同一公式), 不含费用; 费用与已实现盈亏两列来自账本成交记录, 委托记录没有'

/** 日小计的四个数。桌面与手机各渲染一遍, **算式只有这一份** —— 两端各写一份
 * reduce, 迟早会在其中一边漏掉一项(手机端的费用/兑现原本就是这么漏掉的)。 */
function daySum(rows: FlowItem[]) {
  return {
    buy: rows.filter(t => t.side === 'BUY').reduce((s, t) => s + t.price * t.qty, 0),
    sell: rows.filter(t => t.side !== 'BUY').reduce((s, t) => s + t.price * t.qty, 0),
    fee: rows.reduce((s, t) => s + (t.fee ?? 0), 0),
    pnl: rows.reduce((s, t) => s + (t.realized_pnl ?? 0), 0),
  }
}
/** 费用格的 title: 有拆分就列拆分, 没有就说清账本没记(数字后面那个 * 是同一件事)。 */
function feeTitle(t: FlowItem): string {
  return t.fee_detail
    ? Object.entries(t.fee_detail).filter(([, v]) => v)
        .map(([k, v]) => `${FEE_CN[k] || k} ${v.toFixed(2)}`).join(' · ')
    : '账本没有记这笔的费用拆分'
}

export function TradeFlowTable({ items, showModel = false, emptyHint }: {
  items: FlowItem[]
  showModel?: boolean
  emptyHint?: string
}) {
  if (!items.length) {
    return <div className="py-6 text-center text-xs text-secondary">{emptyHint || '暂无成交流水'}</div>
  }
  // items 已按时间倒序; 同一天天然挨在一起, 在日期变化处插分隔行(与迁出前同一做法)
  const days: { date: string; rows: FlowItem[] }[] = []
  for (const t of items) {
    const d = String(t.date || '').slice(0, 10) || '日期未知'
    if (!days.length || days[days.length - 1].date !== d) days.push({ date: d, rows: [] })
    days[days.length - 1].rows.push(t)
  }
  // 两列按数据决定显隐: 用 /actions 的调用方不会凭空多出两个空列
  const hasFee = items.some(t => t.fee != null)
  const hasPnl = items.some(t => t.realized_pnl != null)
  // /actions 带 reason(委托理由), /trades 不带 —— 整列「—」既占宽度又和相邻列糊在
  // 一起像乱码, 所以同样按数据决定显隐。
  const hasReason = items.some(t => t.reason)
  const cols = 4 + (showModel ? 1 : 0) + (hasFee ? 1 : 0) + (hasPnl ? 1 : 0) + (hasReason ? 1 : 0)

  return (
    <>
      {/* 桌面: 表格 */}
      <div className="hidden overflow-x-auto md:block">
        <table className="w-full text-xs">
          <thead className="border-b border-border text-secondary">
            <tr>
              <th className="py-1.5 text-left">证券</th>
              {showModel && <th className="text-left">模型</th>}
              <th className="text-right">时间</th>
              <th className="text-right">价 × 量</th>
              <th className="text-right" title={AMOUNT_HINT}>金额</th>
              {hasFee && <th className="text-right" title="佣金 + 印花税 + 过户费 + 冲击成本; 悬停看拆分">费用</th>}
              {hasPnl && <th className="text-right" title="卖出记录才有: 该笔卖出相对持仓成本兑现的盈亏">已实现盈亏</th>}
              {hasReason && <th className="pl-3 text-left">原因</th>}
            </tr>
          </thead>
          <tbody>
            {days.map(g => {
              const sum = daySum(g.rows)
              return (
                <Fragment key={g.date}>
                  <tr className="bg-base/70">
                    <td colSpan={cols} className="px-1 py-1 text-[11px] font-semibold text-secondary" title={AMOUNT_HINT}>
                      {g.date} · {g.rows.length} 笔 · 买入 {money(sum.buy)} · 卖出 {money(sum.sell)}
                      {hasFee && <> · 费用 {sum.fee.toFixed(2)}</>}
                      {hasPnl && sum.pnl !== 0 && <> · 兑现 <span className={pnlClass(sum.pnl)}>{signMoney2(sum.pnl)}</span></>}
                    </td>
                  </tr>
                  {g.rows.map((t, i) => (
                    <tr key={`${g.date}-${i}`} className="border-t border-border/30">
                      <td className="py-1">
                        <span className={t.side === 'BUY' ? 'text-bull' : 'text-bear'}>{t.side === 'BUY' ? '买' : '卖'}</span>
                        {' '}<SecurityName name={t.name} code={t.code} />
                      </td>
                      {showModel && <td className="max-w-[12rem] truncate text-secondary">{t.modelName || DASH}</td>}
                      <td className="text-right font-mono text-secondary">
                        {t.time || <span className="text-secondary/60" title="该历史记录没有成交时间字段">{DASH}</span>}
                      </td>
                      <td className="text-right font-mono text-secondary">{price(t.price)} × {money(t.qty)}</td>
                      <td className="text-right font-mono">{money2(t.price * t.qty)}</td>
                      {hasFee && (
                        <td className="text-right font-mono text-muted">
                          {t.fee == null ? <span title="该记录没有费用字段">{DASH}</span> : (
                            <span className={t.fee_detail ? 'cursor-help' : ''} title={feeTitle(t)}>
                              {t.fee.toFixed(2)}{t.fee_detail ? '' : '*'}
                            </span>
                          )}
                        </td>
                      )}
                      {hasPnl && (
                        <td className={`text-right font-mono ${t.realized_pnl != null && t.realized_pnl !== 0
                          ? pnlClass(t.realized_pnl) : 'text-secondary'}`}>
                          {t.realized_pnl != null ? signMoney2(t.realized_pnl)
                            : <span title={t.side === 'BUY' ? '买入不产生已实现盈亏' : '该卖出记录没有已实现盈亏字段'}>{DASH}</span>}
                        </td>
                      )}
                      {hasReason && <td className="pl-3 text-secondary">{t.reason || DASH}</td>}
                    </tr>
                  ))}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>

      {/* 手机: 卡片 */}
      <div className="space-y-2 md:hidden">
        {days.map(g => {
          const sum = daySum(g.rows)
          return (
            <div key={g.date}>
              <div className="rounded bg-base/70 px-2 py-1 text-[11px] font-semibold text-secondary" title={AMOUNT_HINT}>
                {g.date} · {g.rows.length} 笔 · 买 {money(sum.buy)} · 卖 {money(sum.sell)}
                {hasFee && <> · 费 {sum.fee.toFixed(2)}</>}
                {hasPnl && sum.pnl !== 0 && <> · 兑现 <span className={pnlClass(sum.pnl)}>{signMoney2(sum.pnl)}</span></>}
              </div>
              {g.rows.map((t, i) => (
                <div key={`${g.date}-${i}`} className="border-b border-border/30 px-1 py-1.5 text-[11px]">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="min-w-0 truncate">
                      <span className={t.side === 'BUY' ? 'text-bull' : 'text-bear'}>{t.side === 'BUY' ? '买' : '卖'}</span>
                      {' '}<SecurityName name={t.name} code={t.code} />
                    </span>
                    <span className="shrink-0 font-mono text-secondary">{t.time || DASH}</span>
                  </div>
                  <div className="mt-0.5 flex items-baseline justify-between gap-2 text-secondary">
                    <span className="font-mono">{price(t.price)} × {money(t.qty)} = {money2(t.price * t.qty)}</span>
                    {showModel && <span className="min-w-0 truncate">{t.modelName || ''}</span>}
                  </div>
                  {(hasFee || hasPnl) && (
                    <div className="mt-0.5 flex items-baseline gap-x-3 text-secondary">
                      {hasFee && (
                        <span className="font-mono">费 {t.fee == null
                          ? <span title="该记录没有费用字段">{DASH}</span>
                          : <span className={t.fee_detail ? 'cursor-help' : ''} title={feeTitle(t)}>
                              {t.fee.toFixed(2)}{t.fee_detail ? '' : '*'}</span>}</span>
                      )}
                      {hasPnl && (
                        <span className="font-mono">兑现 {t.realized_pnl != null
                          ? <span className={t.realized_pnl !== 0 ? pnlClass(t.realized_pnl) : ''}>{signMoney2(t.realized_pnl)}</span>
                          : <span title={t.side === 'BUY' ? '买入不产生已实现盈亏' : '该卖出记录没有已实现盈亏字段'}>{DASH}</span>}</span>
                      )}
                    </div>
                  )}
                  {t.reason && <div className="mt-0.5 text-secondary/80">{t.reason}</div>}
                </div>
              ))}
            </div>
          )
        })}
      </div>
    </>
  )
}
