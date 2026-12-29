import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'

interface GateResp {
  intraday_gate?: { regime?: string; label?: string; open_allowed?: boolean | null
    data_status?: string; median_chg_5d?: number; up_down_ratio_5d?: number
    rule?: string; error?: string }
  nn_gate?: { exposure?: number; label?: string; above?: boolean; data_status?: string
    index?: number; reference?: number; as_of?: string; rule?: string; error?: string }
}


export function MarketGateBar() {
  // 手机端 b: 本条在滚动容器外, 不随滚动收起; <768px 默认折成一行, 点开才展开
  const [expanded, setExpanded] = useState(false)
  const gate = useQuery({
    queryKey: ['market-gate'], refetchInterval: 120_000,
    queryFn: () => api.marketGate<GateResp>(),
  })
  const ig = gate.data?.intraday_gate
  const ng = gate.data?.nn_gate
  if (!ig && !ng) return null
  const igBad = ig?.data_status !== 'ready'
  const ngBad = ng?.data_status !== 'ready'
  const regimeCls = igBad ? 'bg-warning/10 text-warning'
    : ig?.regime === 'weak' ? 'bg-emerald-500/10 text-emerald-600'
    : ig?.regime === 'strong' ? 'bg-bull/10 dark:bg-bull/5 text-bull'
    : 'bg-surface text-secondary ring-1 ring-border/40'
  const nnCls = ngBad ? 'bg-warning/10 text-warning'
    : (ng?.exposure ?? 1) >= 1 ? 'bg-bull/10 dark:bg-bull/5 text-bull'
    : 'bg-emerald-500/10 text-emerald-600'
  return (
    <div className="rounded-card border border-border bg-surface mb-4 text-xs max-md:mb-0 md:px-4 md:py-2.5">
      {/* 手机端内边距放在折叠按钮上, 整条 40px 都是触控区; 下方滚动区自带 py-6, 手机不再另留外边距 */}
      <button
        type="button" onClick={() => setExpanded(v => !v)} aria-expanded={expanded}
        className="flex w-full items-center gap-2 px-4 py-2.5 text-left md:hidden"
      >
        <span className="text-secondary font-medium">市场总闸</span>
        {!expanded && ig && <span className={`px-2 py-0.5 rounded ${regimeCls}`}>{ig.label ?? '数据异常'}</span>}
        {!expanded && ng && <span className={`px-2 py-0.5 rounded ${nnCls}`}>{ng.label ?? '数据异常'}</span>}
        <span className="ml-auto text-secondary" aria-hidden="true">{expanded ? '▴' : '▾'}</span>
      </button>
      <div className={`flex-wrap items-center gap-x-6 gap-y-1.5 max-md:px-4 max-md:pb-2.5 md:flex ${expanded ? 'flex' : 'hidden'}`}>
        <span className="text-secondary font-medium max-md:hidden">市场总闸</span>
        {ig && (
          <span className="flex items-center gap-1.5" title={ig.rule}>
            <span className="text-secondary">盘中信号</span>
            <span className={`px-2 py-0.5 rounded ${regimeCls}`}>{ig.label ?? '数据异常'}</span>
            {!igBad && (
              <span className="text-secondary">
                5日中位{(ig.median_chg_5d ?? 0) > 0 ? '+' : ''}{ig.median_chg_5d}% · 涨跌比{ig.up_down_ratio_5d}
              </span>
            )}
          </span>
        )}
        {ng && (
          <span className="flex items-center gap-1.5" title={ng.rule}>
            <span className="text-secondary">NN趋势择时</span>
            <span className={`px-2 py-0.5 rounded ${nnCls}`}>{ng.label ?? '数据异常'}</span>
            {!ngBad && ng.index != null && ng.reference != null && (
              <span className="text-secondary">
                指数{ng.index} {ng.above ? '>' : '<'} 参考值 {ng.reference}
              </span>
            )}
          </span>
        )}
        <span className="text-[10px] text-secondary/70 ml-auto">弱市暂停盘中开仓，模型仓位由已配置的提供方给出</span>
      </div>
    </div>
  )
}
