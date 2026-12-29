/**
 * 持仓页签 —— 表格主数据来自 `/api/models/{id}/account`(它带 price_source / priced
 * 这些"这个价是怎么来的"的诚实字段), **建仓日另外从 `/runtime` 并进来**。
 *
 * 查询与建仓日拼接逻辑在 `useModelPositions`(交易页的单模型筛选态也复用同一份,
 * 两处共一份逻辑, 不各写一遍)。
 */
import { PositionsTable } from '@/components/models/PositionsTable'
import { useModelPositions } from '@/lib/useModelPositions'

export function PositionsTab({ id }: { id: string }) {
  const { account: d, isLoading, isError, entryDates, entryStatus } = useModelPositions(id)
  return (
    <section className="rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
        <h3 className="text-sm font-semibold text-foreground">持仓明细 ({d?.positions.length ?? 0})</h3>
        <span className="text-[11px] text-secondary">
          成本价 = 成本额 ÷ 数量 · 市值 = 数量 × 最新价 · 浮动盈亏 = 市值 − 成本额
        </span>
        <span className="ml-auto cursor-help text-[11px] text-secondary"
          title="建仓日取自 /api/models/{id}/runtime 的持仓项 entry_date(账本里那只票最早一笔未平掉的买入日); 持有天数是今天减建仓日的自然日数, 不是交易日数。">
          建仓日来自持仓账本 · 持有天数按自然日算
        </span>
      </div>
      <div className="p-3">
        {isLoading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
          : isError ? <div className="py-8 text-center text-xs text-danger">加载失败</div>
          : <PositionsTable positions={d?.positions ?? []} totalAsset={d?.total_asset} cash={d?.cash}
              entryDates={entryDates} entryStatus={entryStatus} />}
      </div>
    </section>
  )
}
