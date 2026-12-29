/**
 * 全部持仓(跨模型合并) —— 阶段1 用**并行拉每个上架模型的 `/account`** 拼出来,
 * 没有后端聚合接口就不假装有一个。
 *
 * 单个模型请求失败**只让那一行显示「加载失败」**, 不让整页红 —— 17 个模型里挂一个
 * 就整页空白, 是最容易把人卡住的失败模式。
 *
 * 「按股票聚合」看的是集中度: 同一只票被几个模型同时持有、合计压了多少钱。
 *
 * `?model=<id>` 时切到单模型筛选态(交易页「模型交易」点行进来的入口, 见 Trading.tsx)——
 * 停留在交易页语境, 不跳去模型详情页; 无这个参数时行为与阶段1完全一致。
 */
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQueries, useQuery } from '@tanstack/react-query'
import { KpiTile } from '@/components/models/KpiTile'
import { PositionsTable } from '@/components/models/PositionsTable'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useModelPositions } from '@/lib/useModelPositions'
import { DASH, SecurityName, costPrice, money, money2, pct, pnlClass, price } from '../models/shared'

interface Row {
  code: string; name: string; modelId: string; modelName: string
  qty: number; availableQty: number; costPrice: number; lastPrice: number
  marketValue: number; pnl: number; pnlPct: number
}

export function AllPositions() {
  const [sp, setSp] = useSearchParams()
  const modelId = sp.get('model') ?? ''
  // 只在筛选态才需要模型名(表头/清除按钮用), 未筛选时不发这个请求。
  const nameQ = useQuery({
    queryKey: QK.modelAccounts, queryFn: () => api.modelAccounts(), staleTime: 60_000, enabled: !!modelId,
  })

  if (modelId) {
    const modelName = nameQ.data?.items.find(m => m.id === modelId)?.name ?? modelId
    return <SingleModelPositions modelId={modelId} modelName={modelName}
      onClear={() => { const n = new URLSearchParams(sp); n.delete('model'); setSp(n) }} />
  }
  return <AllModelsPositions />
}

/** 单模型筛选态 —— KPI 与表格都换成该模型口径, 不是全局数字换皮。 */
function SingleModelPositions({ modelId, modelName, onClear }: {
  modelId: string; modelName: string; onClear: () => void
}) {
  const { account, isLoading, isError, entryDates, entryStatus } = useModelPositions(modelId)
  const positions = account?.positions ?? []
  const totalMv = positions.reduce((s, p) => s + p.market_value, 0)
  const totalPnl = positions.reduce((s, p) => s + p.pnl, 0)
  const maxPos = positions.length ? positions.reduce((a, b) => (b.market_value > a.market_value ? b : a)) : null
  const maxPosPct = maxPos && account?.total_asset ? maxPos.market_value / account.total_asset : null

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-card border border-border bg-surface px-4 py-2.5 text-xs">
        <span className="text-secondary">只看 <span className="font-medium text-foreground">{modelName}</span> 的持仓</span>
        <button onClick={onClear} className="ml-auto rounded px-2 py-1 text-accent hover:bg-elevated">
          清除筛选 · 看全部模型
        </button>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile label="持仓笔数" value={String(positions.length)} sub={`${modelName}`}
          title="该模型当前持仓的股票数量。" />
        <KpiTile label="持仓市值" value={money(totalMv)} title="该模型 Σ(数量 × 最新价)。" />
        <KpiTile label="浮动盈亏" value={`${totalPnl >= 0 ? '+' : ''}${money(totalPnl)}`} cls={pnlClass(totalPnl)}
          sub={totalMv - totalPnl !== 0 ? `${((totalPnl / (totalMv - totalPnl)) * 100).toFixed(2)}%(相对成本)` : ''}
          title="该模型 Σ(市值 − 成本额)。" />
        <KpiTile label="最大单一持仓占比" value={maxPosPct != null ? pct(maxPosPct) : DASH}
          sub={maxPos ? (maxPos.name || maxPos.code) : ''}
          title="该模型持仓市值最大的一只 ÷ 总资产 —— 单模型下「同时持有」没意义, 换成集中度。" />
      </div>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">持仓明细 ({positions.length})</h3>
          <span className="text-[11px] text-secondary">
            成本价 = 成本额 ÷ 数量 · 市值 = 数量 × 最新价 · 浮动盈亏 = 市值 − 成本额
          </span>
        </div>
        <div className="p-3">
          {isLoading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
            : isError ? <div className="py-8 text-center text-xs text-danger">加载失败</div>
            : <PositionsTable positions={positions} totalAsset={account?.total_asset} cash={account?.cash}
                entryDates={entryDates} entryStatus={entryStatus} />}
        </div>
      </section>
    </div>
  )
}

/** 全部模型合并态 —— 阶段1 原有实现, 逻辑与展现均未改动。 */
function AllModelsPositions() {
  const [agg, setAgg] = useState(false)
  const accountsQ = useQuery({ queryKey: QK.modelAccounts, queryFn: () => api.modelAccounts(), staleTime: 60_000 })
  const models = accountsQ.data?.items ?? []

  const results = useQueries({
    queries: models.map(m => ({
      queryKey: QK.modelAccount(m.id),
      queryFn: () => api.modelAccount(m.id),
      staleTime: 60_000,
    })),
  })

  const failed = models.filter((_, i) => results[i]?.isError)
  const loading = accountsQ.isLoading || results.some(r => r.isLoading)

  // 直接算, 不 useMemo: useQueries 每次返回新数组, memo 的依赖永远变 —— 那种写法只是
  // 看起来省了事。数据量是 17 个模型 × 几十个持仓, 每次渲染重算的成本可以忽略。
  const rows: Row[] = []
  models.forEach((m, i) => {
    for (const p of results[i]?.data?.positions ?? []) {
      rows.push({
        code: p.code, name: p.name || '', modelId: m.id, modelName: m.name,
        qty: p.qty, availableQty: p.available_qty, costPrice: p.cost_price, lastPrice: p.last_price,
        marketValue: p.market_value, pnl: p.pnl, pnlPct: p.pnl_pct,
      })
    }
  })
  rows.sort((a, b) => b.marketValue - a.marketValue)

  const groupedMap = new Map<string, { code: string; name: string; qty: number; marketValue: number; pnl: number; models: string[] }>()
  for (const r of rows) {
    const e = groupedMap.get(r.code) ?? { code: r.code, name: r.name, qty: 0, marketValue: 0, pnl: 0, models: [] }
    e.qty += r.qty; e.marketValue += r.marketValue; e.pnl += r.pnl
    if (!e.name && r.name) e.name = r.name
    e.models.push(r.modelName)
    groupedMap.set(r.code, e)
  }
  const grouped = [...groupedMap.values()].sort((a, b) => b.marketValue - a.marketValue)

  const totalMv = rows.reduce((s, r) => s + r.marketValue, 0)
  const totalPnl = rows.reduce((s, r) => s + r.pnl, 0)
  const multi = grouped.filter(g => g.models.length > 1)

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile label="持仓笔数" value={String(rows.length)}
          sub={`${grouped.length} 只不同股票 · ${models.length} 个模型`}
          title="一个模型持有一只票记一笔; 同一只票被多个模型持有会记多笔。" />
        <KpiTile label="合计持仓市值" value={money(totalMv)}
          title="Σ(数量 × 最新价), 逐个模型的 /account 快照相加。" />
        <KpiTile label="合计浮动盈亏" value={`${totalPnl > 0 ? '+' : ''}${money(totalPnl)}`} cls={pnlClass(totalPnl)}
          sub={totalMv - totalPnl !== 0 ? `${((totalPnl / (totalMv - totalPnl)) * 100).toFixed(2)}%(相对成本)` : ''}
          title="Σ(市值 − 成本额)。分母是合计成本额 = 合计市值 − 合计浮动盈亏。" />
        <KpiTile label="被多个模型同时持有" value={`${multi.length} 只`}
          sub={multi.length ? multi.slice(0, 3).map(g => g.name || g.code).join(' / ') : '无重叠'}
          title="同一只票被 ≥2 个模型持有 —— 集中度风险看这里。" />
      </div>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">{agg ? `按股票聚合 (${grouped.length})` : `全部持仓 (${rows.length})`}</h3>
          <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-secondary">
            <input type="checkbox" checked={agg} onChange={e => setAgg(e.target.checked)} className="accent-accent" />
            按股票聚合
          </label>
          {failed.length > 0 && (
            <span className="text-[11px] text-warning" title={failed.map(m => m.name).join(', ')}>
              ⚠ {failed.length} 个模型的持仓加载失败, 已从合计中剔除
            </span>
          )}
        </div>
        <div className="p-3">
          {loading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
          : rows.length === 0 ? <div className="py-8 text-center text-xs text-secondary">当前没有任何持仓</div>
          : agg ? <AggTable rows={grouped} totalMv={totalMv} /> : <FlatTable rows={rows} totalMv={totalMv} />}
          {failed.length > 0 && (
            <div className="mt-2 space-y-1">
              {failed.map(m => (
                <div key={m.id} className="rounded border border-danger/30 bg-danger/5 px-2 py-1 text-[11px] text-danger">
                  {m.name}: 加载失败(该模型的 /account 请求出错, 其余模型不受影响)
                </div>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  )
}

function FlatTable({ rows, totalMv }: { rows: Row[]; totalMv: number }) {
  return (
    <>
      <div className="hidden overflow-x-auto md:block">
        <table className="w-full text-xs">
          <thead className="border-b border-border text-secondary">
            <tr>
              <th className="py-1.5 text-left">证券</th>
              <th className="text-left">所属模型</th>
              <th className="text-right">持仓 / 可用</th>
              <th className="text-right">成本 / 现价</th>
              <th className="text-right">市值</th>
              <th className="text-right">浮动盈亏</th>
              <th className="text-right">占合计市值</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(r => (
              <tr key={`${r.modelId}-${r.code}`} className="border-t border-border/30">
                <td className="py-1.5"><SecurityName name={r.name} code={r.code} /></td>
                <td className="max-w-[14rem] truncate text-secondary">{r.modelName}</td>
                <td className="text-right font-mono">{money(r.qty)} / {money(r.availableQty)}</td>
                <td className="text-right font-mono">{costPrice(r.costPrice)} <span className="text-secondary">/ {price(r.lastPrice)}</span></td>
                <td className="text-right font-mono">{money(r.marketValue)}</td>
                <td className={`text-right font-mono ${pnlClass(r.pnl)}`}>
                  {r.pnl > 0 ? '+' : ''}{money2(r.pnl)}
                  <div className="text-[10px] leading-tight">{r.pnlPct > 0 ? '+' : ''}{(r.pnlPct ?? 0).toFixed(2)}%</div>
                </td>
                <td className="text-right font-mono text-secondary">{totalMv > 0 ? pct(r.marketValue / totalMv) : DASH}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="space-y-2 md:hidden">
        {rows.map(r => (
          <div key={`${r.modelId}-${r.code}`} className="rounded border border-border bg-base/40 p-2.5 text-[11px]">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate font-medium text-foreground"><SecurityName name={r.name} code={r.code} /></div>
                <div className="truncate text-secondary">{r.modelName}</div>
              </div>
              <div className={`text-right font-mono ${pnlClass(r.pnl)}`}>
                <div>{r.pnl > 0 ? '+' : ''}{money2(r.pnl)}</div>
                <div>{r.pnlPct > 0 ? '+' : ''}{(r.pnlPct ?? 0).toFixed(2)}%</div>
              </div>
            </div>
            <div className="mt-1 flex flex-wrap gap-x-3 text-secondary">
              <span>{money(r.qty)}/{money(r.availableQty)} 股</span>
              <span>成本 {costPrice(r.costPrice)} · 现价 {price(r.lastPrice)}</span>
              <span>市值 {money(r.marketValue)}</span>
            </div>
          </div>
        ))}
      </div>
    </>
  )
}

function AggTable({ rows, totalMv }: {
  rows: { code: string; name: string; qty: number; marketValue: number; pnl: number; models: string[] }[]
  totalMv: number
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="border-b border-border text-secondary">
          <tr>
            <th className="py-1.5 text-left">证券</th>
            <th className="text-right">持有模型数</th>
            <th className="text-right">合计持仓</th>
            <th className="text-right">合计市值</th>
            <th className="text-right">合计浮动盈亏</th>
            <th className="text-right">占合计市值</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(g => (
            <tr key={g.code} className="border-t border-border/30">
              <td className="py-1.5"><SecurityName name={g.name} code={g.code} /></td>
              <td className="text-right font-mono" title={g.models.join(' / ')}>
                <span className={g.models.length > 1 ? 'cursor-help text-warning' : ''}>{g.models.length}</span>
              </td>
              <td className="text-right font-mono">{money(g.qty)}</td>
              <td className="text-right font-mono">{money(g.marketValue)}</td>
              <td className={`text-right font-mono ${pnlClass(g.pnl)}`}>{g.pnl > 0 ? '+' : ''}{money2(g.pnl)}</td>
              <td className="text-right font-mono text-secondary">{totalMv > 0 ? pct(g.marketValue / totalMv) : DASH}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
