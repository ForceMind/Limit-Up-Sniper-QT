import { useState, Fragment } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { toast } from '@/components/Toast'
import { api } from '@/lib/api'

/** 席位明细(游资标识)展开面板 */
function SeatProfiles() {
  const q = useQuery({ queryKey: ['seat-profiles'], queryFn: () => api.seatProfiles() })
  const [open, setOpen] = useState(false)
  const profiles = q.data?.profiles ?? []
  return (
    <div className="rounded-card border border-border bg-surface mb-3">
      <button onClick={() => setOpen(o => !o)} className="btn-wrap w-full flex items-center justify-between px-4 py-3 text-sm">
        <span className="font-semibold text-foreground">🎯 游资席位画像 <span className="text-[10px] font-normal text-secondary">上榜行为+次日溢价</span></span>
        <span className="text-xs text-secondary">{open ? '收起' : `展开(${profiles.length}个游资)`}</span>
      </button>
      {open && (
        <div className="px-4 pb-3">
          {q.data?.note ? <div className="text-xs text-secondary py-2">{q.data.note}</div>
          : <div className="overflow-auto max-h-96">
            <table className="w-full text-xs">
              <thead className="text-secondary sticky top-0 bg-surface"><tr className="text-left">
                <th className="py-1.5">游资/营业部</th><th>标签</th><th className="text-right">上榜</th>
                <th className="text-right">净买(亿)</th><th className="text-right">次日均溢价</th><th className="text-right">胜率</th></tr></thead>
              <tbody>{profiles.map((p, i) => (
                <tr key={i} className="border-t border-border/40">
                  <td className="py-1.5 truncate max-w-[180px]">{p.dept}</td>
                  <td><span className="text-[10px] px-1 rounded bg-accent/10 text-accent">{p.tag}</span></td>
                  <td className="text-right font-mono">{p.appearances}</td>
                  <td className={`text-right font-mono ${p.net_yi>=0?'text-red-500':'text-green-600'}`}>{p.net_yi}</td>
                  <td className={`text-right font-mono ${(p.avg_next_ret??0)>=0?'text-red-500':'text-green-600'}`}>{p.avg_next_ret!=null?p.avg_next_ret+'%':'—'}</td>
                  <td className="text-right font-mono text-secondary">{p.win_rate!=null?p.win_rate+'%':'—'}<span className="text-[9px] text-muted"> ({p.samples})</span></td>
                </tr>))}</tbody>
            </table>
          </div>}
        </div>
      )}
    </div>
  )
}

function SeatsPanel({ code, date }: { code: string; date: string }) {
  const q = useQuery({ queryKey: ['lhb-seats', code, date], queryFn: () => api.lhbSeats(code, date) })
  if (q.isLoading) return <div className="p-3 text-xs text-secondary">席位加载中…</div>
  const d = q.data
  if (!d || (!d.buy.length && !d.sell.length)) return <div className="p-3 text-xs text-secondary">该日无席位明细</div>
  const money = (n: number) => Math.abs(n) >= 1e8 ? `${(n / 1e8).toFixed(2)}亿` : `${(n / 1e4).toFixed(0)}万`
  const Tag = ({ t }: { t: string }) => !t ? null : (
    <span className={`ml-1.5 rounded px-1.5 py-0.5 text-[10px] font-medium ${
      t === '机构' ? 'bg-blue-500/15 text-blue-500'
      : t === '北向资金' ? 'bg-violet-500/15 text-violet-500'
      : t.includes('散户') ? 'bg-secondary/15 text-secondary'
      : t.includes('量化') || t.includes('Quant') ? 'bg-cyan-500/15 text-cyan-600'
      : 'bg-red-500/15 text-red-500 font-semibold'   // 游资
    }`}>{t}</span>
  )
  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-3 p-3 bg-base/60">
      <div>
        <div className="text-[11px] font-semibold text-red-500 mb-1">买入席位(前五)</div>
        {d.buy.map((s, i) => (
          <div key={i} className="flex items-center justify-between text-[11px] py-1 border-b border-border/30">
            <span className="min-w-0 truncate">{s.dept}<Tag t={s.tag} /></span>
            <span className="shrink-0 font-mono text-red-500 ml-2">买 {money(s.buy)}</span>
          </div>
        ))}
      </div>
      <div>
        <div className="text-[11px] font-semibold text-green-600 mb-1">卖出席位(前五)</div>
        {d.sell.map((s, i) => (
          <div key={i} className="flex items-center justify-between text-[11px] py-1 border-b border-border/30">
            <span className="min-w-0 truncate">{s.dept}<Tag t={s.tag} /></span>
            <span className="shrink-0 font-mono text-green-600 ml-2">卖 {money(s.sell)}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

/** 亿元/万元自适应 */
function money(n: number): string {
  const abs = Math.abs(n)
  if (abs >= 1e8) return `${(n / 1e8).toFixed(2)}亿`
  if (abs >= 1e4) return `${(n / 1e4).toFixed(0)}万`
  return n.toFixed(0)
}
function amtClass(n: number): string {
  return n > 0 ? 'text-red-500' : n < 0 ? 'text-green-500' : 'text-secondary'
}

export function LHB() {
  const qc = useQueryClient()
  const [search, setSearch] = useState('')
  const [expand, setExpand] = useState('')   // "code|date"
  const q = useQuery({ queryKey: ['lhb', search], queryFn: () => api.lhb({ limit: 200, search }) })
  const items = q.data?.items ?? []

  const sync = useMutation({
    mutationFn: () => api.lhbSync(30),
    onSuccess: (r) => { toast(`已同步 ${r.written} 条龙虎榜(${r.start}~${r.end})`, 'success'); qc.invalidateQueries({ queryKey: ['lhb'] }) },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  return (
    <div className="flex flex-col h-full">

      <SeatProfiles />
<PageHeader title="龙虎榜" subtitle="东财龙虎榜 · 游资席位/资金博弈 · 净买入横截面信号(配合连板/换手研究打板)" />

      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="max-w-4xl mx-auto space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索代码/名称"
              className="h-9 flex-1 min-w-40 px-3 rounded border border-border bg-surface text-sm" />
            <button onClick={() => sync.mutate()} disabled={sync.isPending}
              className="h-9 px-4 rounded bg-accent text-white text-sm disabled:opacity-50">
              {sync.isPending ? '同步中…' : '同步近30天'}
            </button>
          </div>

          {q.data && (
            <div className="text-xs text-secondary">
              共 {q.data.total} 条{q.data.latest_date ? ` · 最新 ${q.data.latest_date}` : ''}
            </div>
          )}

          {q.isLoading ? (
            <div className="text-sm text-secondary py-10 text-center">加载中…</div>
          ) : items.length === 0 ? (
            <div className="rounded-card border border-border bg-surface p-10 text-center">
              <div className="text-sm text-foreground mb-1">还没有龙虎榜数据</div>
              <div className="text-xs text-secondary mb-4">点「同步近30天」从东财拉取龙虎榜明细。盘后调度器每交易日也会自动累积。</div>
              <button onClick={() => sync.mutate()} disabled={sync.isPending}
                className="h-9 px-4 rounded bg-accent text-white text-sm disabled:opacity-50">同步近30天</button>
            </div>
          ) : (
            <div className="rounded-card border border-border bg-surface overflow-hidden">
              <table className="w-full text-sm">
                <thead className="text-xs text-secondary border-b border-border">
                  <tr>
                    <th className="text-left py-2.5 px-3">证券</th>
                    <th className="text-left">日期</th>
                    <th className="text-right">净买入</th>
                    <th className="text-right">买入</th>
                    <th className="text-right px-3">卖出</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((r, i) => {
                    const key = `${r.symbol}|${r.date}`
                    return (
                      <Fragment key={`${r.symbol}-${r.date}-${i}`}>
                        <tr className="border-b border-border/40 hover:bg-base/50 cursor-pointer"
                          title="点击查看买卖席位(游资标识)"
                          onClick={() => setExpand(expand === key ? '' : key)}>
                          <td className="py-2 px-3">
                            <div className="font-medium text-foreground">{r.name || r.symbol} <span className="text-[10px] text-accent">{expand === key ? '▲席位' : '▼席位'}</span></div>
                            <div className="text-[10px] text-secondary">{r.symbol}</div>
                          </td>
                          <td className="text-secondary text-xs">{r.date}</td>
                          <td className={`text-right font-semibold ${amtClass(r.net_amount)}`}>{money(r.net_amount)}</td>
                          <td className="text-right text-red-500/80">{money(r.buy_amount)}</td>
                          <td className="text-right text-green-500/80 px-3">{money(r.sell_amount)}</td>
                        </tr>
                        {expand === key && (
                          <tr><td colSpan={5}><SeatsPanel code={r.symbol} date={r.date} /></td></tr>
                        )}
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}

          <p className="text-[11px] text-secondary leading-relaxed">
            <b>研究提示:</b>龙虎榜净买入是横截面资金信号(净买入越大,游资越看好),配合连板梯队与换手率研究打板。
            但席位资金≠必涨,次日仍受市场情绪 regime 影响;这里如实呈现数据供你研究,不做买卖建议。
          </p>
        </div>
      </div>
    </div>
  )
}
