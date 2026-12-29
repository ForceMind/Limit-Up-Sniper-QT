/** 券商 APP 式 KPI 方块: 标签 + 大数 + 一行小注, 说明挂在 title 上。 */
import type { ReactNode } from 'react'

export function KpiTile({ label, value, sub, cls = 'text-foreground', title, emphasis = false }: {
  label: string
  value: ReactNode
  sub?: ReactNode
  cls?: string
  title?: string
  /** 一组 KPI 里最该先被看到的那一两块(总资产 / 累计盈亏)用大一号字, 其余保持 18px —— 四块等权时眼睛没有落点。 */
  emphasis?: boolean
}) {
  return (
    <div className="rounded-card border border-border bg-surface px-3.5 py-2.5" title={title}>
      <div className={`text-[11px] text-secondary ${title ? 'cursor-help' : ''}`}>{label}</div>
      {/* 强调块的大数不折行(.num 已带 tabular-nums)。非强调块不加 nowrap: 「3 只 · 97.0%」这类
          带空格的组合值在 375px 两列网格里加了 nowrap 会越过卡片边框, 折成两行是更好的退化。 */}
      <div className={`mt-0.5 font-semibold leading-tight num ${emphasis ? 'whitespace-nowrap text-2xl' : 'text-lg'} ${cls}`}>{value}</div>
      {sub != null && sub !== '' && <div className="mt-0.5 text-[10px] leading-tight text-secondary">{sub}</div>}
    </div>
  )
}
