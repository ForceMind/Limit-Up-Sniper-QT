/**
 * 交割类列表(成交/已清仓/委托/风控拒单)共用的展示口径, 与旧 PC(index.html 的
 * dealTime/_rangeCut/_bySide)同一套规则。拆出来是因为四个面板各自一个组件,
 * 同一条规则不能在四处各抄一份。
 */
import { DASH } from './format'

/** 成交时间点: 有 time(盘中入场 bar 时刻)显 MM-DD HH:MM, 否则只有日期 */
export function dealTime(row: { date?: string; time?: string }): string {
  const d = String(row.date || '')
  const t = String(row.time || '')
  if (t) return (d ? d.slice(5) + ' ' : '') + t.slice(0, 5)
  return d || DASH
}

export function sideTone(side: string | undefined): 'bull' | 'bear' | '' {
  const s = String(side || '').toUpperCase()
  if (s === 'BUY') return 'bull'
  if (s === 'SELL') return 'bear'
  return ''
}

export function sideText(side: string | undefined): string {
  const s = String(side || '').toUpperCase()
  if (s === 'BUY') return '买入'
  if (s === 'SELL') return '卖出'
  return s || DASH
}

export const RANGE_OPTIONS = [
  { key: '1d', label: '昨日' },
  { key: '3d', label: '近三天' },
  { key: '7d', label: '近7天' },
  { key: '1m', label: '近一个月' },
  { key: 'all', label: '全部' },
] as const
export type RangeKey = (typeof RANGE_OPTIONS)[number]['key']

const RANGE_DAYS: Record<Exclude<RangeKey, 'all'>, number> = { '1d': 1, '3d': 3, '7d': 7, '1m': 30 }

/**
 * 时间段下限(含), 空串 = 不限。`today` 传上海时区的今天(useDateLookback().maxDate)。
 *
 * 旧 PC 的 _rangeCut 用 `new Date()` 减天数再 toISOString(): 那是 UTC 日期, 上海
 * 0~8 点之间会比上海日期早一天, "近7天"实际放进来 8 天(与 useDate.ts 里日期下限
 * 差一天是同一个坑)。这里按 UTC 午夜做纯日历日减法, 不经过浏览器本地时区。
 */
export function rangeCut(range: RangeKey, today: string): string {
  if (range === 'all') return ''
  const d = new Date(`${today}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() - RANGE_DAYS[range])
  return d.toISOString().slice(0, 10)
}
