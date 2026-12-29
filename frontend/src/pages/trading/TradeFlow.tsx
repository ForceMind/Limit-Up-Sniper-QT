/**
 * 成交流水(跨模型合并) —— 并行拉每个上架模型的 `/trades?limit=200`(阶段2 起, 原是
 * `/actions`)再按时间归并, 带费用拆分与已实现盈亏, 与模型详情「交割」页签同一份
 * `TradeFlowTable` 组件、同一个数据源。与「全部持仓」同一个失败策略: 挂掉的模型
 * 单独列出来, 不让整页红。
 *
 * ⚠️ 仍是"每模型最近 200 笔归并", 不是全量分页 —— 跨模型场景下各自翻页会让归并
 * 排序失去意义(某模型翻到第2页而别的模型还在第1页, 时间线会断)。要看某一个模型的
 * 完整历史, 去它的详情页「交割」页签(那里是真分页)。
 */
import { useState } from 'react'
import { useQueries, useQuery } from '@tanstack/react-query'
import { TradeFlowTable, type FlowItem } from '@/components/models/TradeFlowTable'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

const LIMIT = 200

export function TradeFlow() {
  const [modelId, setModelId] = useState('')
  const [side, setSide] = useState('')
  const [month, setMonth] = useState('')

  const accountsQ = useQuery({ queryKey: QK.modelAccounts, queryFn: () => api.modelAccounts(), staleTime: 60_000 })
  const models = accountsQ.data?.items ?? []
  const results = useQueries({
    queries: models.map(m => ({
      queryKey: QK.modelTrades(m.id, `flow-${LIMIT}`),
      queryFn: () => api.modelTrades(m.id, { limit: LIMIT }),
      staleTime: 60_000,
    })),
  })
  const failed = models.filter((_, i) => results[i]?.isError)
  const excludedTotal = results.reduce((s2, r) => s2 + (r.data?.excluded_reversed ?? 0), 0)
  const loading = accountsQ.isLoading || results.some(r => r.isLoading)

  const all: FlowItem[] = []
  models.forEach((m, i) => {
    for (const t of results[i]?.data?.items ?? []) {
      all.push({ ...t, modelId: m.id, modelName: m.name })
    }
  })
  // 归并排序键 = 日期 + 时间; 缺时间的排到当天最后(不用日期冒充时间)
  all.sort((a, b) => `${b.date} ${b.time || ''}`.localeCompare(`${a.date} ${a.time || ''}`))

  const months = [...new Set(all.map(t => String(t.date || '').slice(0, 7)).filter(Boolean))].sort().reverse()
  const rows = all.filter(t => {
    if (modelId && t.modelId !== modelId) return false
    if (side && t.side !== side) return false
    if (month && String(t.date || '').slice(0, 7) !== month) return false
    return true
  })

  return (
    <section className="rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
        <h3 className="text-sm font-semibold text-foreground">成交流水 ({rows.length})</h3>
        <span className="text-[11px] text-secondary">
          每个上架模型最近 {LIMIT} 笔成交归并(含费用与已实现盈亏)
          {excludedTotal > 0 && `; 另有 ${excludedTotal} 笔停牌误卖冲正配对已排除`}
        </span>
        <span className="ml-auto" />
        <select value={modelId} onChange={e => setModelId(e.target.value)}
          className="h-7 max-w-[12rem] rounded border border-border bg-base px-2 text-xs">
          <option value="">全部模型</option>
          {models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
        <div className="flex gap-1 rounded-btn bg-elevated p-0.5">
          {([['', '全部'], ['BUY', '买入'], ['SELL', '卖出']] as const).map(([k, l]) => (
            <button key={k || 'all'} onClick={() => setSide(k)}
              className={`h-7 rounded px-2.5 text-xs ${side === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>{l}</button>
          ))}
        </div>
        <select value={month} onChange={e => setMonth(e.target.value)}
          className="h-7 rounded border border-border bg-base px-2 text-xs">
          <option value="">全部月份</option>
          {months.map(x => <option key={x} value={x}>{x}</option>)}
        </select>
      </div>
      <div className="p-3">
        {loading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
          : <TradeFlowTable items={rows} showModel emptyHint={all.length ? '没有匹配的成交' : '暂无成交流水'} />}
        {failed.length > 0 && (
          <div className="mt-2 space-y-1">
            {failed.map(m => (
              <div key={m.id} className="rounded border border-danger/30 bg-danger/5 px-2 py-1 text-[11px] text-danger">
                {m.name}: 加载失败(该模型的成交记录请求出错, 其余模型不受影响)
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  )
}
