import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const html = readFileSync(new URL('../user_frontend/index.html', import.meta.url), 'utf8')
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].find(m => m[1].includes('createApp({'))[1]

for (const zone of ['Asia/Shanghai', 'America/Los_Angeles', 'Pacific/Kiritimati', 'UTC']) {
  test('Shanghai history cutoffs in ' + zone, () => {
    const previous = process.env.TZ
    try {
      process.env.TZ = zone
      let now
      const app = vm.runInNewContext(script, {
        Vue: { createApp: options => ({ mount: () => options }) },
        Date: class extends Date {
          constructor(...args) { super(...(args.length ? args : [now])) }
        },
      })
      const ctx = { ...app.methods, asOf: '2023-01-01', _bySide: rows => rows }
      ctx._rangeCut = app.computed._rangeCut.call(ctx)
      for (const [instant, today, yesterday] of [
        ['2024-12-31T15:59:59Z', '2024-12-31', '2024-12-30'],
        ['2024-12-31T16:00:00Z', '2025-01-01', '2024-12-31'],
        ['2024-02-29T16:00:00Z', '2024-03-01', '2024-02-29'],
        ['2024-03-11T06:30:00Z', '2024-03-11', '2024-03-10'],
      ]) {
        now = instant
        ctx.updateClock()
        assert.equal(ctx.marketDate, today)
        assert.equal(ctx._rangeCut('1d'), yesterday)
        assert.equal(ctx.asOf, '2023-01-01')
      }
      assert.equal(ctx._rangeCut('all'), '')
      assert.equal(ctx._rangeCut('1m'), '2024-02-10')
      assert.equal(ctx._rangeCut('7d'), '2024-03-04')
      ctx.dealRange = ctx.closedRange = '3d'
      ctx.historyDeals = ctx.closedPositions = ['2024-03-07', '2024-03-08'].map(date => ({ date, exit_date: date }))
      assert.deepEqual(app.computed.historyDealsFiltered.call(ctx), ctx.historyDeals.slice(1))
      assert.deepEqual(app.computed.closedFiltered.call(ctx), ctx.closedPositions.slice(1))
    } finally {
      if (previous === undefined) delete process.env.TZ
      else process.env.TZ = previous
    }
  })
}
