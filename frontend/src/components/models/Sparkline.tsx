/**
 * 迷你净值走势 —— 列表页每行一个, 20+ 个同屏, 所以是**纯 SVG 不是 ECharts**
 * (echarts 块 507KB, 为一行 60px 的图把它拉进列表页首屏不值)。
 *
 * 不造线的三条: 点数 <2 显示「无快照」占位; 全平(max==min)画一条水平中线而不是
 * 让 (v-min)/(max-min) 变成 0/0; 颜色按**首尾**比较取涨红跌绿, 与全站一致。
 */
interface Props {
  /** 逐日盯市权益, 已按时间升序 */
  points: { date: string; total: number }[]
  width?: number
  height?: number
  /** 无数据时的占位文案 */
  emptyText?: string
  title?: string
}

export function Sparkline({ points, width = 88, height = 26, emptyText = '无快照', title }: Props) {
  const vals = points.map(p => p.total).filter(v => typeof v === 'number' && isFinite(v))
  if (vals.length < 2) {
    return (
      <span className="inline-block rounded border border-dashed border-border px-1.5 py-0.5 text-[10px] text-muted"
        title={title ?? '该模型还没有足够的逐日权益快照(需要至少 2 个交易日)'}>{emptyText}</span>
    )
  }
  const min = Math.min(...vals), max = Math.max(...vals)
  const span = max - min
  const dx = width / (vals.length - 1)
  // span=0(全平)时所有点落在中线, 不做除零
  const y = (v: number) => (span === 0 ? height / 2 : height - ((v - min) / span) * (height - 2) - 1)
  const d = vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${(i * dx).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const up = vals[vals.length - 1] >= vals[0]
  const stroke = up ? 'var(--bull, #ef4444)' : 'var(--bear, #16a34a)'
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="overflow-visible"
      role="img" aria-label={title ?? '净值走势'}>
      {/* SVG 的 tooltip 走 <title> 子元素, title 属性在 SVG 上无效 */}
      {title && <title>{title}</title>}
      <path d={d} fill="none" stroke={stroke} strokeWidth={1.3} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}
