/**
 * 交割页签: 成交流水(按日分组 + 日小计) | 已清仓(可展开看每笔)。
 *
 * 两个子视图是两个视角, 不是同一张表的两种排序: 流水回答"都发生过什么交易",
 * 已清仓回答"每一笔完整的买进卖出赚了多少、拿了几个交易日"。
 * 阶段2 起数据源换成 `/trades`(账本成交): 带 fee / fee_detail(佣金/印花税/过户费/
 * 冲击成本) / realized_pnl, 且**筛选与分页在后端做** —— 前端不再把 200 条拉回来
 * 自己 filter, 那样翻不到更早的记录。冲正配对由后端排除, 与 `/actions` 同一判据。
 */
import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ClosedPositionsTable } from '@/components/models/ClosedPositionsTable'
import { TradeFlowTable } from '@/components/models/TradeFlowTable'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

const PAGE_SIZE = 100

export function LedgerTab({ id }: { id: string }) {
  const [sub, setSub] = useState<'flow' | 'closed'>('flow')
  const [side, setSide] = useState('')
  const [month, setMonth] = useState('')
  const [kw, setKw] = useState('')

  const [page, setPage] = useState(0)
  // 筛选交给后端: side/month 变了就回第一页, 否则会停在一个不存在的页码上
  const acts = useQuery({
    queryKey: QK.modelTrades(id, `${side}|${month}|${page}`),
    queryFn: () => api.modelTrades(id, { limit: PAGE_SIZE, offset: page * PAGE_SIZE, side: side || undefined, month: month || undefined }),
  })
  const closed = useQuery({ queryKey: QK.modelClosed(id), queryFn: () => api.modelClosedPositions(id) })

  const items = useMemo(() => acts.data?.items ?? [], [acts.data])
  const total = acts.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const months = useMemo(() => {
    const s = new Set<string>()
    for (const t of items) if (t.date) s.add(t.date.slice(0, 7))
    for (const c of closed.data?.items ?? []) if (c.exit_date) s.add(c.exit_date.slice(0, 7))
    return [...s].sort().reverse()
  }, [items, closed.data])

  const q = kw.trim().toLowerCase()
  // side/month 已由后端筛过, 这里只做代码/名称关键词(后端没有该参数)。
  // ⚠️ 关键词只作用于**当前页**, 页脚会说明这一点 —— 不然会以为"搜不到就是没有"。
  const flowRows = q
    ? items.filter(t => `${t.code} ${t.name || ''}`.toLowerCase().includes(q))
    : items
  const closedRows = (closed.data?.items ?? []).filter(c => {
    if (month && c.exit_date.slice(0, 7) !== month) return false
    if (q && !`${c.code} ${c.name || ''}`.toLowerCase().includes(q)) return false
    return true
  })

  return (
    <section className="rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
        <div className="flex gap-1 rounded-btn bg-elevated p-0.5">
          {([['flow', `成交流水 (${total})`], ['closed', `已清仓 (${closed.data?.total ?? 0})`]] as const).map(([k, l]) => (
            <button key={k} onClick={() => setSub(k)}
              className={`h-7 rounded px-3 text-xs ${sub === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>{l}</button>
          ))}
        </div>
        <span className="ml-auto" />
        {sub === 'flow' && (
          <div className="flex gap-1 rounded-btn bg-elevated p-0.5">
            {([['', '全部'], ['BUY', '买入'], ['SELL', '卖出']] as const).map(([k, l]) => (
              <button key={k || 'all'} onClick={() => { setSide(k); setPage(0) }}
                className={`h-7 rounded px-2.5 text-xs ${side === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>{l}</button>
            ))}
          </div>
        )}
        <select value={month} onChange={e => { setMonth(e.target.value); setPage(0) }}
          className="h-7 rounded border border-border bg-base px-2 text-xs">
          <option value="">全部月份</option>
          {months.map(x => <option key={x} value={x}>{x}</option>)}
        </select>
        <input value={kw} onChange={e => setKw(e.target.value)} type="search" placeholder="代码 / 名称"
          className="h-7 w-32 rounded border border-border bg-base px-2 text-xs" />
      </div>
      <div className="p-3">
        {sub === 'flow' ? (
          acts.isLoading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
            : acts.isError ? <div className="py-8 text-center text-xs text-danger">加载失败</div>
            : <>
                <TradeFlowTable items={flowRows}
                  emptyHint={items.length ? '没有匹配的成交' : '暂无成交流水(上架后平台每交易日自动运行)'} />
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-secondary">
                  <span>
                    第 {page * PAGE_SIZE + 1}–{Math.min((page + 1) * PAGE_SIZE, total)} 笔 / 共 {total} 笔
                    {acts.data?.excluded_reversed ? `(另有 ${acts.data.excluded_reversed} 笔停牌误卖冲正配对已排除)` : ''}
                  </span>
                  {q && <span className="text-warning">关键词只筛当前页, 换页再搜</span>}
                  {pages > 1 && (
                    <span className="ml-auto flex items-center gap-1">
                      <button disabled={page === 0} onClick={() => setPage(p2 => p2 - 1)}
                        className="h-6 rounded border border-border px-2 disabled:opacity-40">上一页</button>
                      <span className="font-mono">{page + 1} / {pages}</span>
                      <button disabled={page >= pages - 1} onClick={() => setPage(p2 => p2 + 1)}
                        className="h-6 rounded border border-border px-2 disabled:opacity-40">下一页</button>
                    </span>
                  )}
                </div>
              </>
        ) : (
          closed.isLoading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
            : closed.isError ? <div className="py-8 text-center text-xs text-danger">加载失败</div>
            : <>
                <ClosedPositionsTable items={closedRows}
                  emptyHint={(closed.data?.total ?? 0) ? '没有匹配的已清仓周期' : '暂无已清仓记录(需要一只票完整走完买入→全部卖出)'} />
                <div className="mt-2 text-[11px] text-secondary">
                  一次完整的建仓→全部卖出为一个周期; 点行展开当次每一天的成交。净盈亏 = 卖出额 − 买入额 − 费用。
                </div>
              </>
        )}
      </div>
    </section>
  )
}
