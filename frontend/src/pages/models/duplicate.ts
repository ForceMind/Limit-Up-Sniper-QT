import type { QuantModel } from '@/lib/api'

export function isCopy(m: Pick<QuantModel, 'lineage'>) {
  return !!m.lineage?.duplicated_from
}

export function pendingStart(m: { status: string; listed?: boolean; start_date?: string }, today: string) {
  return m.status !== 'archived' && (m.listed || m.status === 'running') && !!m.start_date && m.start_date > today
}

export function copyName(prefix: string, date: string) {
  return date ? prefix + '·' + date.slice(5).replace('-', '') + '起跑' : ''
}

export function dateIssue(day: string, today: string, holidays: string[], taken: string[]) {
  if (!day) return '请选择开始交易日'
  if (day <= today) return '开始交易日必须晚于今天'
  const weekday = new Date(day + 'T00:00:00Z').getUTCDay()
  if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(day) || !weekday || weekday === 6 || holidays.includes(day))
    return day + ' 不是交易日'
  if (taken.includes(day)) return day + ' 已有副本，请选择其他日期'
  return ''
}

export function copyPayload(multi: boolean, dates: string[], name: string) {
  return multi ? { start_dates: dates, name: name.trim() } : { start_date: dates[0], name: name.trim() }
}
