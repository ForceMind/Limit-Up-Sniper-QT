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

      <div className={`mt-0.5 font-semibold leading-tight num ${emphasis ? 'whitespace-nowrap text-2xl' : 'text-lg'} ${cls}`}>{value}</div>
      {sub != null && sub !== '' && <div className="mt-0.5 text-[10px] leading-tight text-secondary">{sub}</div>}
    </div>
  )
}
