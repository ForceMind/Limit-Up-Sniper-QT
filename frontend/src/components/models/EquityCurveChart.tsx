/**
 * 收益曲线(累计收益率 + 回撤双 grid + dataZoom)。
 *
 * 结构照 `pages/backtest/charts/StrategyNavChart.tsx`(同一套 useECharts / 双 grid /
 * inside+slider dataZoom / axis tooltip), 差别只有两处: 颜色从 CSS variables 现取
 * (那个文件写死了 slate 色号, 亮色主题下偏灰), 以及 y 轴是**累计收益率**而不是资金额
 * —— 不同资金档的模型放一起看时, 百分比才可比。
 *
 * ⚠️ 曲线口径由调用方负责标注: 阶段1 的 `run_curve` 是按已实现盈亏逐日累加、
 * **不含持仓浮动盈亏**的阶梯线, 与"逐日盯市权益"不是一回事。
 */
import { useMemo } from 'react'
import { useECharts } from '@/pages/backtest/charts/useECharts'
import { chartPalette, useIsDark } from './chartTheme'

export interface CurvePoint { date: string; equity: number }

interface Props {
  data: CurvePoint[]
  /** 累计收益率的基数; 缺省用曲线首点 */
  initial?: number
  height?: number
  /** 数据不足时显示的原因(不画假线) */
  emptyHint?: string
}

/** 向上取到 1 / 2 / 2.5 / 5 × 10^k 的"好看"步长(x ≤ 0 返回 0)。 */
function niceCeil(x: number): number {
  if (!(x > 0)) return 0
  const p = Math.pow(10, Math.floor(Math.log10(x)))
  const f = x / p
  const n = f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10
  return n * p
}

export function EquityCurveChart({ data, initial, height = 300, emptyHint }: Props) {
  const dark = useIsDark()
  const option = useMemo(() => {
    if (!data || data.length < 2) return null
    const c = chartPalette(dark)
    const base = initial && initial > 0 ? initial : data[0].equity
    const dates = data.map(d => d.date.slice(0, 10))
    const rets = data.map(d => (base > 0 ? (d.equity / base - 1) * 100 : 0))
    // 回撤 = 相对**运行最大值**的跌幅(与 live_metrics 的口径一致, 负数向下画)
    const dd: number[] = []
    let peak = -Infinity, ddMin = 0
    for (const d of data) {
      peak = Math.max(peak, d.equity)
      const v = peak > 0 ? (d.equity / peak - 1) * 100 : 0
      dd.push(v)
      if (v < ddMin) ddMin = v
    }
    const pctFmt = (v: number) => `${v.toFixed(2)}%`

    // 子图不到 60px 高, 这里按数据算死 2 档(步长取 1/2/2.5/5 的整数量级), 配合
    // showMinLabel=false 可见刻度就是 0 与 -1 步, 不随量程变。dataZoom 缩放时回撤轴
    // 不再跟着缩放数据重算量程 —— 回撤的幅度尺子固定反而更好比。
    const ddStep = niceCeil(-ddMin / 2)
    return {
      animation: false,
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      // 回撤子图给到 ~58px(默认 300 高): 原来 top 70% 只剩 46px, 刻度标签之间只有 3~4px
      grid: [
        { left: 58, right: 16, top: 12, bottom: '38%' },
        { left: 58, right: 16, top: '66%', bottom: 44 },
      ],
      xAxis: [
        {
          type: 'category', data: dates, gridIndex: 0,
          axisLabel: { show: false }, axisTick: { show: false },
          axisPointer: { show: true, type: 'line' },
          axisLine: { lineStyle: { color: c.axis } },
        },
        {
          type: 'category', data: dates, gridIndex: 1,
          // hideOverlap 按实际像素宽度隐藏互相压叠的日期标签(手机端 d): 原来按点数/6 固定
          // interval, 375px 下 6 个 10 字符标签叠成一团; interval 交给 auto 让 hideOverlap 接管
          axisLabel: { color: c.text, fontSize: 10, interval: 'auto', hideOverlap: true },
          axisTick: { show: false },
          axisPointer: { show: true, type: 'line' },
          axisLine: { lineStyle: { color: c.axis } },
        },
      ],
      yAxis: [
        {
          type: 'value', gridIndex: 0, scale: true, name: '累计收益率', splitNumber: 4,
          nameTextStyle: { color: c.text, fontSize: 10, padding: [0, 0, 4, 0] },
          axisLabel: { color: c.text, fontSize: 10, formatter: (v: number) => `${v.toFixed(1)}%` },
          splitLine: { lineStyle: { color: c.split } },
          axisLine: { show: false },
        },
        {
          // 回撤子图只有 ~58px 高: 默认 splitNumber 会挤出一串重叠的刻度标签;
          // 最底那个刻度紧贴 x 轴日期标签, 不显示(值仍在 tooltip 里)
          type: 'value', gridIndex: 1, max: 0, name: '回撤', splitNumber: 2,
          ...(ddMin < 0 && ddStep > 0 ? { min: -Math.ceil(-ddMin / ddStep) * ddStep, interval: ddStep } : {}),
          nameTextStyle: { color: c.text, fontSize: 10, padding: [0, 0, 4, 0] },
          axisLabel: { color: c.text, fontSize: 10, showMinLabel: false, formatter: (v: number) => `${v.toFixed(1)}%` },
          splitLine: { lineStyle: { color: c.split } },
          axisLine: { show: false },
        },
      ],
      dataZoom: [
        { type: 'inside', xAxisIndex: [0, 1], filterMode: 'filter', zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false },
        {
          type: 'slider', xAxisIndex: [0, 1], filterMode: 'filter', height: 16, bottom: 10,
          borderColor: c.axis, fillerColor: c.fill('accent', 0.16),
          handleStyle: { color: c.text, borderColor: c.text },
          textStyle: { color: c.text, fontSize: 10 }, brushSelect: false,
        },
      ],
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tooltipBg, borderColor: c.tooltipBorder,
        textStyle: { color: c.text, fontSize: 12 },
        formatter: (params: any) => {
          const d = params[0]?.axisValue ?? ''
          const i = params[0]?.dataIndex ?? 0
          let html = `<div style="font-size:11px;margin-bottom:4px">${d}</div>`
          for (const p of params) {
            if (p.value == null) continue
            html += `<div style="display:flex;justify-content:space-between;gap:16px">
              <span style="color:${p.color}">${p.seriesName}</span>
              <span style="font-family:monospace">${pctFmt(p.value as number)}</span></div>`
          }
          html += `<div style="display:flex;justify-content:space-between;gap:16px;opacity:.7">
            <span>权益</span><span style="font-family:monospace">${data[i]?.equity.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}</span></div>`
          return html
        },
      },
      series: [
        {
          name: '累计收益率', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: rets,
          symbol: 'none', lineStyle: { color: c.accent, width: 2 },
          areaStyle: {
            color: {
              type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
              colorStops: [
                { offset: 0, color: c.fill('accent', 0.18) },
                { offset: 1, color: c.fill('accent', 0.01) },
              ],
            } as any,
          },
        },
        {
          name: '回撤', type: 'line', xAxisIndex: 1, yAxisIndex: 1, data: dd,
          symbol: 'none', lineStyle: { color: c.danger, width: 1 },
          areaStyle: { color: c.fill('danger', 0.14) },
        },
      ],
    } as any
  }, [data, initial, dark])

  const chartRef = useECharts(option, [dark])

  if (!data || data.length < 2) {
    return (
      <div className="rounded border border-dashed border-border/60 px-4 py-10 text-center text-[11px] text-secondary">
        {emptyHint || '曲线数据点不足(至少需要 2 个点), 不画假线'}
      </div>
    )
  }
  return (
    <div>
      <div className="flex flex-wrap items-center gap-4 px-4 pb-1">
        <span className="flex items-center gap-1.5 text-[10px] text-secondary">
          <span className="h-0.5 w-3 rounded bg-accent" />累计收益率
        </span>
        <span className="flex items-center gap-1.5 text-[10px] text-secondary">
          <span className="h-0.5 w-3 rounded bg-red-400/60" />回撤
        </span>
        <span className="ml-auto text-[10px] text-muted">滚轮缩放 · 拖动平移</span>
      </div>
      <div ref={chartRef} style={{ height }} />
    </div>
  )
}
