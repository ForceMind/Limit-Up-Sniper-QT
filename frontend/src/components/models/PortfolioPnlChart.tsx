/**
 * 组合盈亏曲线 —— 全部上架模型的逐日盯市盈亏合计(金额, 不是收益率)。
 *
 * 为什么画金额而不是收益率: 各模型上架时间不同, 合计收益率的分母(合计本金)会随
 * 模型陆续入列而跳变, 那条线的涨跌里混着"又上架了一个模型"这种与业绩无关的台阶。
 * 盈亏是可加的 —— 模型入列前那几天它的盈亏就是 0, 加起来天然正确。
 *
 * 缺失日按**前值补齐**(该模型那天没落快照, 盈亏不变), 但**入列之前不补** ——
 * 补了就等于说"它上架前就已经亏着/赚着", 那是无中生有。
 */
import { useMemo } from 'react'
import { useECharts } from '@/pages/backtest/charts/useECharts'
import { chartPalette, useIsDark } from './chartTheme'

export interface PnlPoint { date: string; pnl: number; covered: number }

/** 把各模型的权益曲线合成一条盈亏合计线 */
export function buildPortfolioPnl(
  models: { initial_capital: number; curve: { date: string; total: number }[] }[],
): PnlPoint[] {
  const dates = [...new Set(models.flatMap(m => m.curve.map(p => p.date.slice(0, 10))))].sort()
  if (!dates.length) return []
  const idx = models.map(m => {
    const byDate = new Map(m.curve.map(p => [p.date.slice(0, 10), p.total]))
    const first = m.curve.length ? m.curve[0].date.slice(0, 10) : ''
    return { byDate, first, initial: m.initial_capital }
  })
  const out: PnlPoint[] = []
  const last = new Array<number | null>(idx.length).fill(null)
  for (const d of dates) {
    let sum = 0, covered = 0
    idx.forEach((m, i) => {
      if (!m.first || d < m.first) return          // 入列之前: 不补前值, 盈亏就是 0
      const v = m.byDate.get(d)
      if (v != null) last[i] = v
      if (last[i] != null) { sum += last[i]! - m.initial; covered++ }
    })
    out.push({ date: d, pnl: sum, covered })
  }
  return out
}

export function PortfolioPnlChart({ data, height = 260, emptyHint }: {
  data: PnlPoint[]; height?: number; emptyHint?: string
}) {
  const dark = useIsDark()
  const option = useMemo(() => {
    if (data.length < 2) return null
    const c = chartPalette(dark)
    const up = data[data.length - 1].pnl >= 0
    const color = up ? c.bull : c.bear
    return {
      grid: { left: 58, right: 16, top: 24, bottom: 28 },
      tooltip: {
        trigger: 'axis' as const,
        backgroundColor: c.tooltipBg, borderColor: c.tooltipBorder, textStyle: { color: c.text, fontSize: 12 },
        // 与 EquityCurveChart 同一写法: echarts 的 formatter 入参联合类型太宽, 逐一收窄没有收益
        formatter: (params: any) => {
          const p = data[params?.[0]?.dataIndex ?? 0]
          if (!p) return ''
          const sign = p.pnl > 0 ? '+' : ''
          return `${p.date}<br/>合计盈亏 <b>${sign}${p.pnl.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}</b>`
            + `<br/><span style="opacity:.7">当日覆盖 ${p.covered} 个模型</span>`
        },
      },
      xAxis: {
        type: 'category' as const, data: data.map(p => p.date),
        axisLine: { lineStyle: { color: c.axis } }, axisLabel: { color: c.text, fontSize: 10, hideOverlap: true },
      },
      yAxis: {
        type: 'value' as const, scale: true,
        splitLine: { lineStyle: { color: c.split } },
        axisLabel: {
          color: c.text, fontSize: 10,
          formatter: (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}万` : String(v)),
        },
      },
      series: [{
        type: 'line' as const, data: data.map(p => p.pnl), showSymbol: false, smooth: false,
        lineStyle: { color, width: 1.6 },
        areaStyle: { color: c.fill(up ? 'bull' : 'bear', 0.12) },
        markLine: {
          silent: true, symbol: 'none',
          lineStyle: { color: c.axis, type: 'dashed' as const, width: 1 },
          data: [{ yAxis: 0 }],
          label: { show: false },
        },
      }],
    }
  }, [data, dark])
  const ref = useECharts(option)
  if (!option) {
    return <div className="py-10 text-center text-xs text-secondary">{emptyHint || '没有足够的逐日权益快照, 画不出组合曲线'}</div>
  }
  return <div ref={ref} style={{ height }} />
}
