/**
 * 单个模型的持仓明细(桌面表格 / <768px 卡片)。
 *
 * 数量/成本/市值/盈亏来自 `/api/models/{id}/account`; **建仓日由调用方从
 * `/runtime` 的持仓项并进来**(entryDates), 这里不自己发请求, 也不拿别的日期冒充 ——
 * 并不到的那只显示「—」, title 说明是哪一步没给。
 */
import type { PaperPosition } from '@/lib/api'
import { DASH, Dash, SecurityName, costPrice, dayDiff, money, money2, pnlClass, price } from '@/pages/models/shared'

interface Props {
  positions: (PaperPosition & { price_source?: string; priced?: boolean })[]
  /** 算仓位占比的分母; 拿不到就不显示占比列的数字 */
  totalAsset?: number
  cash?: number
  /** code → 建仓日(ISO 串, 取前 10 位)。调用方从 `/runtime` 的 positions 并出来。 */
  entryDates?: Map<string, string>
  /** 建仓日那一路查询的状态 —— 决定「—」的 title 说"还在加载"还是"接口没给" */
  entryStatus?: 'loading' | 'ok' | 'error'
}

/** 建仓日格: 有日期就显示日期 + 已持有几个自然日; 没有就「—」+ 说清是哪一步没给。 */
function EntryCell({ date, status, compact = false }: {
  date?: string; status: Props['entryStatus']; compact?: boolean
}) {
  const today = new Date().toISOString().slice(0, 10)
  if (!date) {
    if (status === 'loading') return <span className="text-secondary">…</span>
    return <Dash why={status === 'error'
      ? '/runtime 接口请求失败, 建仓日取不到 —— 不代表这笔持仓没有建仓日'
      : '/runtime 的持仓项里没有这只票的 entry_date(账本没记建仓日)'} />
  }
  const d = date.slice(0, 10)
  const held = dayDiff(d, today)
  return (
    <span title={`建仓日 ${d}, 持有天数按自然日算(不是交易日)`}>
      {d}
      {held != null && (compact
        ? <span className="text-secondary"> · 持有 {held} 自然日</span>
        : <span className="block text-[10px] leading-tight text-secondary">持有 {held} 自然日</span>)}
    </span>
  )
}

const ALLOC_COLORS = ['#ef4444', '#f97316', '#eab308', '#22c55e', '#14b8a6', '#3b82f6', '#8b5cf6', '#ec4899']

export function PositionsTable({ positions, totalAsset, cash, entryDates, entryStatus = 'ok' }: Props) {
  if (!positions.length) {
    return <div className="py-6 text-center text-xs text-secondary">当前无持仓</div>
  }
  const rows = positions
    .map(p => ({
      ...p,
      _w: totalAsset && totalAsset > 0 ? p.market_value / totalAsset : null,
    }))
    .sort((a, b) => b.market_value - a.market_value)
  const cashPct = totalAsset && totalAsset > 0 && cash != null ? cash / totalAsset : null

  return (
    <div className="space-y-3">
      {/* 仓位构成横条 —— 一眼看出集中在几只票上 */}
      {cashPct != null && (
        <div>
          <div className="flex h-2.5 w-full overflow-hidden rounded bg-elevated">
            {rows.map((p, i) => (
              <span key={p.code} title={`${p.name || p.code} ${((p._w ?? 0) * 100).toFixed(1)}%`}
                style={{ width: `${((p._w ?? 0) * 100).toFixed(3)}%`, background: ALLOC_COLORS[i % ALLOC_COLORS.length] }} />
            ))}
            <span className="flex-1" title={`现金 ${(cashPct * 100).toFixed(1)}%`} />
          </div>
          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-secondary">
            {rows.slice(0, 8).map((p, i) => (
              <span key={p.code} className="flex items-center gap-1">
                <i className="inline-block h-2 w-2 rounded-sm" style={{ background: ALLOC_COLORS[i % ALLOC_COLORS.length] }} />
                {p.name || p.code} {((p._w ?? 0) * 100).toFixed(1)}%
              </span>
            ))}
            {rows.length > 8 && <span className="text-muted">…其余 {rows.length - 8} 只</span>}
            <span>现金 {(cashPct * 100).toFixed(1)}%</span>
          </div>
        </div>
      )}

      {/* 桌面: 表格 */}
      <div className="hidden overflow-x-auto md:block">
        <table className="w-full text-xs">
          <thead className="border-b border-border text-secondary">
            <tr>
              <th className="py-1.5 text-left">证券</th>
              <th className="text-left" title="建仓日 = /runtime 持仓项的 entry_date; 持有天数是今天减建仓日的自然日数, 不是交易日数">建仓日 / 持有</th>
              <th className="text-right" title="可用 &lt; 持仓 = 有当日买入的部分, A股 T+1 次日才可卖">持仓 / 可用</th>
              <th className="text-right">成本 / 现价</th>
              <th className="text-right">市值</th>
              <th className="text-right">浮动盈亏</th>
              <th className="text-right">仓位占比</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(p => (
              <tr key={p.code} className="border-t border-border/30">
                <td className="py-1.5">
                  <span className="font-medium text-foreground"><SecurityName name={p.name} code={p.code} /></span>
                  {p.priced === false && (
                    <span className="ml-1 cursor-help rounded bg-amber-500/15 px-1 text-[10px] text-amber-800 dark:text-amber-500"
                      title="该持仓拿不到最新价, 市值/盈亏按成本价估值 — 数字偏保守">成本价估值</span>
                  )}
                </td>
                <td className="font-mono"><EntryCell date={entryDates?.get(p.code)} status={entryStatus} /></td>
                <td className="text-right font-mono">{money(p.qty)} / {money(p.available_qty)}</td>
                <td className="text-right font-mono">{costPrice(p.cost_price)} <span className="text-secondary">/ {price(p.last_price)}</span></td>
                <td className="text-right font-mono">{money(p.market_value)}</td>
                <td className={`text-right font-mono ${pnlClass(p.pnl)}`}>
                  {p.pnl > 0 ? '+' : ''}{money2(p.pnl)}
                  <div className="text-[10px] leading-tight">{p.pnl_pct > 0 ? '+' : ''}{(p.pnl_pct ?? 0).toFixed(2)}%</div>
                </td>
                <td className="text-right font-mono">
                  {p._w == null ? DASH : `${(p._w * 100).toFixed(2)}%`}
                  {p._w != null && (
                    <div className="mt-0.5 h-1 w-full overflow-hidden rounded bg-elevated">
                      <div className="h-full bg-accent" style={{ width: `${Math.min(100, p._w * 400).toFixed(1)}%` }} />
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* 手机: 卡片 */}
      <div className="space-y-2 md:hidden">
        {rows.map(p => (
          <div key={p.code} className="rounded border border-border bg-base/40 p-2.5 text-xs">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate font-medium text-foreground">{p.name || <span className="font-mono">{p.code}</span>}</div>
                {p.name && <div className="font-mono text-[10px] text-secondary">{p.code}</div>}
              </div>
              <div className={`text-right font-mono ${pnlClass(p.pnl)}`}>
                <div>{p.pnl > 0 ? '+' : ''}{money2(p.pnl)}</div>
                <div className="text-[10px]">{p.pnl_pct > 0 ? '+' : ''}{(p.pnl_pct ?? 0).toFixed(2)}%</div>
              </div>
            </div>
            <div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-0.5 text-[11px] text-secondary">
              <div>持仓/可用 <span className="font-mono text-foreground">{money(p.qty)}/{money(p.available_qty)}</span></div>
              <div>市值 <span className="font-mono text-foreground">{money(p.market_value)}</span></div>
              <div>成本/现价 <span className="font-mono text-foreground">{costPrice(p.cost_price)}/{price(p.last_price)}</span></div>
              <div>仓位 <span className="font-mono text-foreground">{p._w == null ? DASH : `${(p._w * 100).toFixed(2)}%`}</span></div>
              <div className="col-span-2">建仓 <span className="font-mono text-foreground">
                <EntryCell date={entryDates?.get(p.code)} status={entryStatus} compact />
              </span></div>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
