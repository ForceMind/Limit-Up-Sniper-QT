import { describe, expect, it } from 'vitest'
import { copyName, copyPayload, dateIssue, isCopy, pendingStart } from './duplicate'

describe('模型起始日和复制', () => {
  const today = '2026-12-25'
  const day = '2026-12-28'
  it('存量和到期模型不等待，归档不被待开始覆盖', () => {
    const model = { status: 'running', start_date: day }
    expect(pendingStart({ status: 'running' }, today)).toBe(false)
    expect(pendingStart(model, today)).toBe(true)
    expect(pendingStart({ ...model, listed: true, status: 'active' }, today)).toBe(true)
    expect(pendingStart(model, day)).toBe(false)
    expect(pendingStart({ ...model, status: 'archived' }, today)).toBe(false)
    expect(isCopy({ lineage: { duplicated_from: 'm' } })).toBe(true)
    expect(isCopy({ lineage: { parent_id: 'm' } })).toBe(false)
  })
  it('排除今天、周末、休市和已有副本', () => {
    for (const d of ['', today, '2026-12-26', '2026-12-27', '2027-01-01', day]) {
      expect(dateIssue(d, today, ['2027-01-01'], [day])).toBeTruthy()
    }
    expect(dateIssue(day, today, [], [])).toBe('')
  })
  it('单日使用全名，多日使用前缀，不混用参数', () => {
    const name = copyName('动量', day)
    expect(name).toBe('动量·1228起跑')
    expect(copyPayload(false, [day], name)).toEqual({ start_date: day, name })
    const days = [day, '2026-12-29']
    expect(copyPayload(true, days, ' 动量 ')).toEqual({ start_dates: days, name: '动量' })
  })
})
