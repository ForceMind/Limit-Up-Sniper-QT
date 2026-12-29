/**
 * 单笔盈亏分布(柱状直方图)。
 *
 * 数据 = `/api/models/{id}/closed_positions` 每个完整周期的 `net_pnl`
 * (建仓→清仓的净盈亏, 已扣费用) —— 不是逐笔成交, 不重新发明口径。
 * 分箱: 以 0 为界左右对称, 箱数按样本量取 7~15, 亏损箱绿、盈利箱红(A股约定)。
 */
import { useMemo } from 'react'
import { useECharts } from '@/pages/backtest/charts/useECharts'
import { chartPalette, useIsDark } from './chartTheme'

export function PnlHistogram({ values, height = 200 }: { values: number[]; height?: number }) {
  const dark = useIsDark()
  const option = useMemo(() => {
    if (!values.length) return null
    const c = chartPalette(dark)
    const max = Math.max(...values.map(Math.abs)) || 1
    const bins = Math.min(15, Math.max(7, Math.round(Math.sqrt(values.length) * 2) | 1))
    const half = Math.floor(bins / 2)
    const w = max / (half + 0.5)                 // 中间那个箱跨 0, 左右各 half 个
    const counts = new Array(bins).fill(0)
    const edges: [number, number][] = []
    for (let i = 0; i < bins; i++) edges.push([(i - half - 0.5) * w, (i - half + 0.5) * w])
    for (const v of values) {
      let idx = Math.round(v / w) + half
      idx = Math.max(0, Math.min(bins - 1, idx))
      counts[idx] += 1
    }
    const fmt = (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}万` : v.toFixed(0))
    return {
      animation: false,
      grid: { left: 40, right: 12, top: 16, bottom: 30 },
      xAxis: {
        type: 'category',
        data: edges.map(([a, b]) => `${fmt(a)}~${fmt(b)}`),
        axisLabel: { color: c.text, fontSize: 9, interval: 1, rotate: 0 },
        axisTick: { show: false },
        axisLine: { lineStyle: { color: c.axis } },
      },
      yAxis: {
        type: 'value', name: '笔数',
        nameTextStyle: { color: c.text, fontSize: 10 },
        minInterval: 1,
        axisLabel: { color: c.text, fontSize: 10 },
        splitLine: { lineStyle: { color: c.split } },
      },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tooltipBg, borderColor: c.tooltipBorder,
        textStyle: { color: c.text, fontSize: 12 },
        formatter: (p: any) => `净盈亏 ${p[0]?.axisValue} 元<br/>${p[0]?.value} 笔`,
      },
      series: [{
        type: 'bar', data: counts, barCategoryGap: '25%',
        itemStyle: {
          color: (p: any) => (edges[p.dataIndex][1] <= 0 ? c.bear : edges[p.dataIndex][0] >= 0 ? c.bull : c.text),
        },
      }],
    } as any
  }, [values, dark])

  const chartRef = useECharts(option, [dark])
  if (!values.length) {
    return <div className="rounded border border-dashed border-border/60 px-4 py-8 text-center text-[11px] text-secondary">
      还没有完整的建仓→清仓周期, 画不出分布
    </div>
  }
  return <div ref={chartRef} style={{ height }} />
}
