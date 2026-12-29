/**
 * 展示格式化。
 *
 * 唯一原则: **拿不到数就显示「—」, 绝不兜底成 0**。移动端 index.html 的
 * `money(undefined || 0)` 正是这个坑 —— 后端没发的字段静默显示 "0.00",
 * 用户分不出"真的是 0"和"后端没给", 排查了很久才发现是契约缺字段。
 */

export const DASH = '—'

function isNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

/** 金额: 千分位 + 固定小数。null/undefined/NaN → 「—」 */
export function money(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** 带正负号的金额(涨跌语境用) */
export function signedMoney(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return (v > 0 ? '+' : '') + money(v, digits)
}


export function pct(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return (v > 0 ? '+' : '') + v.toFixed(digits) + '%'
}

/** 已经是百分数、但没有涨跌方向的量(胜率等): 不带正负号 —— pct() 的 "+" 只属于涨跌 */
export function pctPlain(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return v.toFixed(digits) + '%'
}

/** 比率(0.4375)转百分数展示 */
export function ratioPct(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return (v * 100).toFixed(digits) + '%'
}


export function drawdown(fraction: unknown, digits = 2): string {
  if (!isNum(fraction)) return DASH
  return (Math.abs(fraction) * 100).toFixed(digits) + '%'
}

export function num(v: unknown, digits = 2): string {
  if (!isNum(v)) return DASH
  return v.toFixed(digits)
}

export function int(v: unknown): string {
  if (!isNum(v)) return DASH
  return String(Math.round(v))
}

/** 金额紧凑显示(亿/万) —— 龙虎榜净买入、成交额这类大数用 */
export function compactMoney(v: unknown): string {
  if (!isNum(v)) return DASH
  const abs = Math.abs(v)
  if (abs >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (abs >= 1e4) return (v / 1e4).toFixed(1) + '万'
  return v.toFixed(0)
}


export function shortTime(v: unknown): string {
  const s = typeof v === 'string' ? v : ''
  if (!s) return DASH
  return s.length >= 16 ? s.slice(5, 16).replace('T', ' ') : s
}

/** A 股语义色: 涨红跌绿。取不到数时不染色。 */
export function tone(v: unknown): '' | 'bull' | 'bear' {
  if (!isNum(v) || v === 0) return ''
  return v > 0 ? 'bull' : 'bear'
}

/** 缺价的持仓行: pnl 恰好等于 0, 必须显示「—」而不是伪装成不赚不亏 */
export function pricedOr(priced: boolean | undefined, render: () => string): string {
  return priced === false ? DASH : render()
}
