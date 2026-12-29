/**
 * 决策日历 — 从 `pages/Trading.tsx` 原样迁出(阶段1 只换位置, 不改行为)。
 *
 * ⚠️ 日历格是语义上必须的 7 列 grid(`grid-cols-7` ×2), 迁走后
 * `backend/tests/test_frontend_responsive_grids.py` 的 ALLOWED 额度要从
 * `pages/Trading.tsx` 挪到本文件路径。
 */
import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { startAnalysis } from '@/lib/stockAnalysisStore'
import { money, pnlClass, price } from '@/pages/models/shared'

/** 决策日历 — 月历看每天买卖决策+原因(用户点名: 像日历一样直观)。盘中模型叠加拒绝记录。 */
export function DecisionCalendar({ id, engine }: { id: string; engine: string }) {
  const now = new Date()
  const [ym, setYm] = useState(`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
  const [selDay, setSelDay] = useState('')
  const [mode, setMode] = useState<'trades' | 'pnl' | 'pct'>('trades')
  // 运行净值曲线 → 逐日收益/收益率(用户点名: 日历要能切换看收益)
  const detail = useQuery({ queryKey: ['model-detail-cal', id], queryFn: () => api.modelDetail(id) })
  const dayPnl = useMemo(() => {
    const m = new Map<string, { pnl: number; pct: number }>()
    const c = detail.data?.run_curve ?? []
    for (let i = 1; i < c.length; i++) {
      const prev = c[i - 1].equity
      if (prev > 0) m.set(c[i].date.slice(0, 10), { pnl: c[i].equity - prev, pct: (c[i].equity / prev - 1) * 100 })
    }
    return m
  }, [detail.data])
  const acts = useQuery({
    queryKey: ['model-actions-cal', id],
    queryFn: async () => {
      const r = await fetch(`/api/models/${id}/actions?limit=500`)
      if (!r.ok) throw new Error('加载失败')
      return r.json() as Promise<{ items: { date: string; side: string; code: string; name?: string; qty: number; price: number; reason?: string; time?: string }[] }>
    },
  })
  const actsData = acts.data
  const byDay = useMemo(() => {
    const m = new Map<string, { buys: number; sells: number; items: NonNullable<typeof actsData>['items'] }>()
    for (const t of actsData?.items ?? []) {
      const d = String(t.date || '').slice(0, 10)
      if (!d) continue
      if (!m.has(d)) m.set(d, { buys: 0, sells: 0, items: [] })
      const e = m.get(d)!
      if (t.side === 'BUY') e.buys++; else e.sells++
      e.items.push(t)
    }
    return m
  }, [actsData])
  const rejected = useQuery({
    queryKey: ['model-dec-cal', id, selDay], enabled: !!selDay && engine === 'intraday_engine',
    queryFn: async () => {
      const p = new URLSearchParams({ model_id: id, date: selDay, limit: '100' })
      try {
        return await api.decisions<{ items: { decision: string; code: string; name?: string; reason: string; score?: number; threshold?: number; sig_title?: string }[] }>(p)
      } catch {
        return { items: [] }
      }
    },
  })
  const [yy, mm] = ym.split('-').map(Number)
  const firstDow = (new Date(yy, mm - 1, 1).getDay() + 6) % 7        // 周一=0
  const daysInMonth = new Date(yy, mm, 0).getDate()
  const shiftMonth = (d: number) => {
    const dt = new Date(yy, mm - 1 + d, 1)
    setYm(`${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`)
    setSelDay('')
  }
  const sel = selDay ? byDay.get(selDay) : undefined
  const rej = (rejected.data?.items ?? []).filter(x => x.decision !== 'bought')
  // 两个数据源都回来了才下"没有任何记录"的结论 —— 只等成交不等权益曲线, 会先闪一下空态。
  const loading = acts.isLoading || detail.isLoading
  // 成交与逐日收益都是跨月的全量 Map, 两个都空 = 任何月份都没东西, 月份切换也没意义。
  const empty = !loading && acts.data != null && byDay.size === 0 && dayPnl.size === 0
  const showGrid = !loading && !acts.isError && !empty
  return (
    <div>
      <div className="flex items-center gap-2 mb-1 flex-wrap">
        <div className="text-xs font-semibold text-foreground">决策日历</div>
        {showGrid && (
          <>
            <button onClick={() => shiftMonth(-1)} className="h-6 w-6 rounded border border-border text-xs hover:bg-base">‹</button>
            <span className="text-xs font-mono text-secondary">{ym}</span>
            <button onClick={() => shiftMonth(1)} className="h-6 w-6 rounded border border-border text-xs hover:bg-base">›</button>
            <span className="mx-1 h-4 w-px bg-border" />
            {([['trades', '决策'], ['pnl', '收益'], ['pct', '收益率']] as const).map(([k, lb]) => (
              <button key={k} onClick={() => setMode(k)}
                className={`h-6 px-2 rounded text-[10px] ${mode === k ? 'bg-accent text-white' : 'border border-border text-secondary hover:bg-base'}`}>{lb}</button>
            ))}
            <span className="text-[10px] text-secondary">点日期看当天决策与原因{engine === 'intraday_engine' ? '(含被拒信号)' : ''}</span>
          </>
        )}
      </div>
      {loading && <div className="py-4 text-center text-[11px] text-secondary">加载中…</div>}
      {!loading && acts.isError && (
        <div className="py-4 text-center text-[11px] text-danger">成交记录加载失败, 不代表没有决策 —— 刷新重试</div>
      )}
      {empty && (
        <div className="py-4 text-[11px] text-secondary">该模型没有任何成交与权益记录, 没有可展示的决策日历</div>
      )}
      {showGrid && (
      <>
      {/* 日历的逐日收益来自 run_curve = 已实现盈亏逐日累加, 不含持仓浮动盈亏;
          含浮动盈亏的那条是「业绩」页签的逐日盯市权益(/runtime 的 equity.curve)。 */}
      {mode !== 'trades' && (
        <div className="mb-1 text-[10px] text-secondary">
          逐日收益按已实现盈亏累加口径, 不含持仓浮动盈亏 —— 含浮动盈亏的逐日盯市权益看「业绩」页签的净值走势
        </div>
      )}
      <div className="grid grid-cols-7 gap-1 text-center text-[10px] text-secondary mb-1">
        {['一', '二', '三', '四', '五', '六', '日'].map(d => <div key={d}>{d}</div>)}
      </div>
      <div className="grid grid-cols-7 gap-1">
        {Array.from({ length: firstDow }).map((_, i) => <div key={`e${i}`} />)}
        {Array.from({ length: daysInMonth }).map((_, i) => {
          const day = `${ym}-${String(i + 1).padStart(2, '0')}`
          const e = byDay.get(day)
          const isSel = day === selDay
          return (
            <button key={day} onClick={() => setSelDay(isSel ? '' : day)}
              className={`rounded border p-1 min-h-[3rem] text-left align-top ${isSel ? 'border-accent bg-accent/10' : e ? 'border-border bg-surface hover:bg-base' : 'border-border/30 bg-base/30'}`}>
              <div className="text-[10px] text-secondary">{i + 1}</div>
              {mode === 'trades' && e && (
                <div className="text-[10px] leading-tight">
                  {e.buys > 0 && <span className="text-bull">买{e.buys}</span>}
                  {e.buys > 0 && e.sells > 0 && ' '}
                  {e.sells > 0 && <span className="text-bear">卖{e.sells}</span>}
                </div>
              )}
              {mode !== 'trades' && (() => { const p = dayPnl.get(day); return p ? (
                <div className={`text-[10px] leading-tight font-mono ${pnlClass(p.pnl)}`}>
                  {mode === 'pnl' ? (p.pnl > 0 ? '+' : '') + money(p.pnl) : (p.pct > 0 ? '+' : '') + p.pct.toFixed(2) + '%'}
                </div>
              ) : null })()}
            </button>
          )
        })}
      </div>
      {selDay && (
        <div className="mt-2 rounded border border-border/60 bg-surface/60 p-2 space-y-1">
          <div className="text-[11px] font-medium text-foreground">{selDay} 决策明细
            {(() => { const p = dayPnl.get(selDay); return p ? (
              <span className={`ml-2 font-mono ${pnlClass(p.pnl)}`}>当日 {(p.pnl > 0 ? '+' : '') + money(p.pnl)} ({(p.pct > 0 ? '+' : '') + p.pct.toFixed(2)}%)</span>
            ) : null })()}
          </div>
          {sel?.items.length ? sel.items.map((t, i) => (
            <div key={i} className="flex flex-wrap items-start justify-between gap-x-2 gap-y-0.5 text-[11px] border-t border-border/30 pt-1">
              <span className="shrink-0">
                <span className={t.side === 'BUY' ? 'text-bull' : 'text-bear'}>{t.side === 'BUY' ? '买' : '卖'}</span>
                {' '}<button onClick={() => startAnalysis(t.code, t.name || '')} className="hover:text-accent hover:underline">{t.name || t.code}</button>
                {' '}<span className="text-secondary font-mono">{t.qty}股@{price(t.price)}</span>
              </span>
              <span className="min-w-0 flex-1 basis-40 text-secondary text-right">{t.reason || '—'}</span>
            </div>
          )) : <div className="text-[11px] text-secondary">当日无成交</div>}
          {engine === 'intraday_engine' && rej.length > 0 && (
            <details className="pt-1">
              <summary className="text-[11px] text-secondary cursor-pointer">被拒/超时信号 {rej.length} 条(点开看原因)</summary>
              {rej.map((d, i) => (
                <div key={i} className="flex flex-wrap items-start justify-between gap-x-2 gap-y-0.5 text-[11px] border-t border-border/20 pt-1 text-secondary">
                  <span className="shrink-0">
                    <button onClick={() => startAnalysis(d.code, d.name || '')} className="hover:text-accent hover:underline">{d.name || d.code}</button>
                    {' '}<span className="font-mono">{d.code}{d.score != null ? ` 分${d.score.toFixed(3)}/阈${(d.threshold ?? 0).toFixed(3)}` : ''}</span>
                  </span>
                  <span className="min-w-0 flex-1 basis-40 text-right">{d.reason}{d.sig_title ? ` · ${d.sig_title.slice(0, 24)}` : ''}</span>
                </div>
              ))}
            </details>
          )}
        </div>
      )}
      </>
      )}
    </div>
  )
}
