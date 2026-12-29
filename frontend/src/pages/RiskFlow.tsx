import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { QueryState } from '@/components/QueryState'
import { api } from '@/lib/api'
import { startAnalysis } from '@/lib/stockAnalysisStore'

const PAGE = 60

interface Rejection { ts: string; account: string; account_label?: string; account_sub?: string; side: string; code: string; name?: string; qty: number; price: number; reasons: string[] }
interface Flow { account: string; account_label?: string; account_sub?: string; date: string; side: string; code: string; name: string; price: number; qty: number; amount: number; fee: number }

export function RiskFlow() {
  const [tab, setTab] = useState<'reject' | 'flow'>('reject')
  const [page, setPage] = useState(0)

  // 因为"这只票被拒了没有 / 它的资金流水长什么样"往往是同一个问题的两面。
  const [fq, setFq] = useState('')
  const [fDate, setFDate] = useState('')
  const [fSide, setFSide] = useState('')
  const reset = () => { setFq(''); setFDate(''); setFSide(''); setPage(0) }
  const hasFilter = !!(fq || fDate || fSide)

  const rej = useQuery({
    queryKey: ['risk-rej', page, fq, fDate], enabled: tab === 'reject',
    queryFn: async () => {
      const p = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
      if (fq) p.set('q', fq)
      if (fDate) p.set('date', fDate)
      return api.riskRejections<{ items: Rejection[]; total: number }>(p)
    },
  })
  const flow = useQuery({
    queryKey: ['cash-flow', page, fq, fDate, fSide], enabled: tab === 'flow',
    queryFn: async () => {
      const p = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
      if (fq) p.set('q', fq)
      if (fDate) p.set('date', fDate)
      if (fSide) p.set('side', fSide)
      return api.cashFlow<{ items: Flow[]; total: number }>(p)
    },
  })
  const totalKnown = tab === 'reject' ? rej.data?.total : flow.data?.total
  const total = totalKnown ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE))

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="风控与资金流水" subtitle="风控拒单记录(拒单必有明确原因) + 模拟盘资金变动明细" />
      <div className="flex-1 overflow-auto px-5 py-5">
        <div className="max-w-5xl mx-auto space-y-4">
          {/* 同 DecisionLens: 中文按钮在窄屏会被 flex 压到逐字换行(竖排)。
              flex-wrap + shrink-0 + whitespace-nowrap 三件套。 */}
          <div className="flex flex-wrap items-center gap-2">
            {(['reject', 'flow'] as const).map(t => (
              <button key={t} onClick={() => { setTab(t); setPage(0) }}
                className={`h-8 px-4 shrink-0 whitespace-nowrap rounded-lg text-xs font-medium ${tab === t ? 'bg-accent text-white' : 'bg-surface ring-1 ring-border/40 text-secondary'}`}>
                {t === 'reject' ? '风控拒单流水' : '资金流水'}
              </button>
            ))}
            <span className="sm:ml-auto shrink-0 whitespace-nowrap text-xs text-secondary self-center">{totalKnown === undefined ? '条数未知' : `共 ${total} 条`}</span>
          </div>


          <div className="flex flex-wrap items-center gap-2">
            <input type="text" value={fq} onChange={e => { setFq(e.target.value); setPage(0) }}
              placeholder="标的代码/名称"
              className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs w-40" />
            <input type="date" value={fDate} onChange={e => { setFDate(e.target.value); setPage(0) }}
              className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs" />
            {tab === 'flow' && (
              <select value={fSide} onChange={e => { setFSide(e.target.value); setPage(0) }}
                className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs">
                <option value="">买卖不限</option>
                <option value="BUY">只看买入</option>
                <option value="SELL">只看卖出</option>
              </select>
            )}
            {hasFilter && (
              <button onClick={reset}
                className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs text-secondary">
                清除筛选
              </button>
            )}
          </div>

          {tab === 'reject' ? (
            <div className="rounded-card border border-border bg-surface overflow-hidden">
              <QueryState query={rej} what="风控拒单记录" isEmpty={d => !d.items.length}
                empty="暂无风控拒单(模型买卖被风控拦截时记录在此, 拒单必有明确原因)">
                {d => <table className="w-full text-xs">
                  <thead className="bg-base/50 text-secondary"><tr className="text-left">
                    <th className="px-3 py-2">时间</th><th className="px-3 py-2">账户</th><th className="px-3 py-2">操作</th>
                    <th className="px-3 py-2">标的</th><th className="px-3 py-2">拒单原因</th></tr></thead>
                  <tbody>{d.items.map((r, i) => (
                    <tr key={i} className="border-t border-border/40">
                      <td className="px-3 py-2 font-mono text-secondary whitespace-nowrap">{r.ts?.slice(5, 16).replace('T', ' ')}</td>
                      <td className="px-3 py-2">
                        <div className="text-foreground">{r.account_label || r.account}</div>
                        {r.account_sub && <div className="text-[10px] text-muted">{r.account_sub}</div>}
                      </td>
                      <td className="px-3 py-2"><span className={r.side === 'BUY' ? 'text-red-500' : 'text-green-600'}>{r.side === 'BUY' ? '买' : '卖'}</span></td>
                      <td className="px-3 py-2">
                        <button onClick={() => startAnalysis(r.code, r.name || '')} className="hover:text-accent hover:underline">{r.name || r.code}</button>
                        <span className="text-secondary font-mono"> {r.code} {r.qty}股@{r.price}</span>
                      </td>
                      <td className="px-3 py-2 text-warning">{(r.reasons || []).join('; ')}</td>
                    </tr>))}</tbody>
                </table>}
              </QueryState>
            </div>
          ) : (
            <div className="rounded-card border border-border bg-surface overflow-hidden">
              <QueryState query={flow} what="资金流水" isEmpty={d => !d.items.length}
                empty="暂无资金流水(上架模型交易后出现)">
                {d => <table className="w-full text-xs">
                  <thead className="bg-base/50 text-secondary"><tr className="text-left">
                    <th className="px-3 py-2">日期</th><th className="px-3 py-2">账户</th><th className="px-3 py-2">操作</th>
                    <th className="px-3 py-2">标的</th><th className="px-3 py-2 text-right">价格×量</th>
                    <th className="px-3 py-2 text-right">金额</th><th className="px-3 py-2 text-right">费用</th></tr></thead>
                  <tbody>{d.items.map((f, i) => (
                    <tr key={i} className="border-t border-border/40">
                      <td className="px-3 py-2 font-mono text-secondary">{f.date}</td>
                      <td className="px-3 py-2 max-w-[160px]">
                        <div className="text-foreground truncate">{f.account_label || f.account}</div>
                        {f.account_sub && <div className="text-[10px] text-muted truncate">{f.account_sub}</div>}
                      </td>
                      <td className="px-3 py-2"><span className={f.side === 'BUY' ? 'text-red-500' : 'text-green-600'}>{f.side === 'BUY' ? '买' : '卖'}</span></td>
                      <td className="px-3 py-2">
                        <button onClick={() => startAnalysis(f.code, f.name || '')} className="hover:text-accent hover:underline">{f.name || f.code}</button>
                        <span className="text-secondary font-mono"> {f.code}</span>
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-secondary">{f.price}×{f.qty}</td>
                      <td className="px-3 py-2 text-right font-mono">{f.amount?.toLocaleString('zh-CN')}</td>
                      <td className="px-3 py-2 text-right font-mono text-muted">{f.fee}</td>
                    </tr>))}</tbody>
                </table>}
              </QueryState>
            </div>
          )}

          <div className="flex items-center justify-center gap-2 text-xs">
            <button disabled={page === 0} onClick={() => setPage(p => p - 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">上一页</button>
            <span className="text-secondary">{page + 1} / {pages}</span>
            <button disabled={page + 1 >= pages} onClick={() => setPage(p => p + 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">下一页</button>
          </div>
        </div>
      </div>
    </div>
  )
}
