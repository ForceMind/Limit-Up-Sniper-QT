/**
 * 月度收益柱 —— 由逐日盯市权益曲线(`/runtime` 的 `equity.curve`)按月分组推导。
 *
 * 口径: 月收益 = 该月最后一个快照的 total ÷ 上一个有快照的月份的最后一个快照 − 1。
 * 首月没有"上月末", 以曲线首点为基 —— 那不是整月, 轴标签带 * 号并在图下注明起点。
 * 只有 1 个快照的月份不出柱(一个点算不出这个月的涨跌), 柱的位置上只留「—」,
 * 不画 0 高的假柱冒充"这个月持平"。
 *
 * ECharts 写法照 EquityCurveChart / PortfolioPnlChart: useECharts + chartPalette,
 * 主题切换随 useIsDark 重算 option。
 */
import { useMemo } from 'react'
import { useECharts } from '@/pages/backtest/charts/useECharts'
import { chartPalette, useIsDark } from './chartTheme'

export interface MonthlyReturn {
  /** YYYY-MM */
  month: string
  /** null = 该月只有 1 个快照, 算不出 */
  ret: number | null
  points: number
  firstDate: string
  lastDate: string
  /** 基数快照(上月末; 首月为曲线首点) */
  baseDate: string
  baseTotal: number
  lastTotal: number
  /** 首月: 以首点为基, 不足整月 */
  partialFirst: boolean
}

/** 纯函数, 与图表分开 —— 图下的说明文字和将来的测试都直接用它。 */
export function monthlyReturns(curve: { date: string; total: number }[]): MonthlyReturn[] {
  if (curve.length < 2) return []
  const sorted = [...curve].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))
  const groups = new Map<string, { date: string; total: number }[]>()
  for (const p of sorted) {
    const ym = p.date.slice(0, 7)
    const g = groups.get(ym)
    if (g) g.push(p); else groups.set(ym, [p])
  }
  const out: MonthlyReturn[] = []
  let prev: { date: string; total: number } | null = null
  for (const [month, pts] of groups) {
    const first = pts[0], last = pts[pts.length - 1]
    const base = prev ?? first
    const ret = pts.length < 2 || base.total <= 0 ? null : last.total / base.total - 1
    out.push({
      month, ret, points: pts.length,
      firstDate: first.date.slice(0, 10), lastDate: last.date.slice(0, 10),
      baseDate: base.date.slice(0, 10), baseTotal: base.total, lastTotal: last.total,
      partialFirst: prev == null,
    })
    prev = last
  }
  return out
}

const fmtPct1 = (r: number) => `${r > 0 ? '+' : ''}${(r * 100).toFixed(1)}%`
const fmtMoney = (n: number) => n.toLocaleString('zh-CN', { maximumFractionDigits: 0 })

export function MonthlyBars({ curve, height = 220, emptyHint }: {
  curve: { date: string; total: number }[]; height?: number; emptyHint?: string
}) {
  const dark = useIsDark()
  const rows = useMemo(() => monthlyReturns(curve), [curve])
  const option = useMemo(() => {
    if (!rows.length) return null
    const c = chartPalette(dark)
    return {
      animation: false,
      grid: { left: 48, right: 16, top: 28, bottom: 28 },
      tooltip: {
        trigger: 'axis' as const,
        backgroundColor: c.tooltipBg, borderColor: c.tooltipBorder, textStyle: { color: c.text, fontSize: 12 },
        // 与 EquityCurveChart 同一写法: echarts 的 formatter 入参联合类型太宽, 逐一收窄没有收益
        formatter: (params: any) => {
          const r = rows[params?.[0]?.dataIndex ?? 0]
          if (!r) return ''
          const head = `<div style="font-size:11px;margin-bottom:4px">${r.month}${r.partialFirst ? ' · 首月, 不足整月' : ''}</div>`
          if (r.ret == null) {
            return head + `<div>只有 1 个快照(${r.firstDate}), 算不出月收益</div>`
          }
          return head
            + `<div style="display:flex;justify-content:space-between;gap:16px"><span>月收益</span><b style="font-family:monospace">${fmtPct1(r.ret)}</b></div>`
            + `<div style="opacity:.7">${r.baseDate} ${fmtMoney(r.baseTotal)} → ${r.lastDate} ${fmtMoney(r.lastTotal)} · ${r.points} 点</div>`
            + `<div style="opacity:.7">${r.partialFirst ? '基数 = 曲线首个快照' : '基数 = 上月最后一个快照'}</div>`
        },
      },
      xAxis: {
        type: 'category' as const,
        data: rows.map(r => (r.partialFirst ? `${r.month}*` : r.month)),
        axisLine: { lineStyle: { color: c.axis } }, axisTick: { show: false },
        axisLabel: { color: c.text, fontSize: 10, hideOverlap: true },
      },
      yAxis: {
        type: 'value' as const,
        splitLine: { lineStyle: { color: c.split } },
        axisLabel: { color: c.text, fontSize: 10, formatter: (v: number) => `${v.toFixed(1)}%` },
      },
      series: [{
        type: 'bar' as const, barMaxWidth: 48,
        label: {
          show: true, fontSize: 10, color: c.text, fontFamily: 'monospace',
          formatter: (p: any) => {
            const r = rows[p?.dataIndex ?? 0]
            return r?.ret == null ? '—' : fmtPct1(r.ret)
          },
        },
        data: rows.map(r => r.ret == null
          // 不出柱: 高度 0 + 完全透明, 画面上只剩「—」标签; 这个 0 不会以任何形式显示出来
          ? { value: 0, itemStyle: { opacity: 0 }, label: { position: 'top' as const } }
          : {
              value: r.ret * 100,
              itemStyle: {
                color: r.ret > 0 ? c.bull : r.ret < 0 ? c.bear : c.text,
                opacity: r.partialFirst ? 0.6 : 1,
              },
              label: { position: r.ret < 0 ? 'bottom' as const : 'top' as const },
            }),
      }],
    }
  }, [rows, dark])
  const ref = useECharts(option, [dark])

  if (!option) {
    return (
      <div className="rounded border border-dashed border-border/60 px-4 py-10 text-center text-[11px] text-secondary">
        {emptyHint || '没有足够的逐日权益快照, 画不出月度收益'}
      </div>
    )
  }
  const first = rows[0]
  const single = rows.filter(r => r.ret == null)
  return (
    <div>
      <div ref={ref} style={{ height }} />
      <div className="mt-1 space-y-0.5 px-1 text-[10px] text-secondary">
        <div>* 首月自 {first.firstDate} 起, 不足整月(以首个快照 {fmtMoney(first.baseTotal)} 为基)</div>
        {single.length > 0 && (
          <div>{single.map(r => r.month).join(' / ')} 只有 1 个快照, 算不出月收益, 不出柱</div>
        )}
      </div>
    </div>
  )
}
