import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { api } from '@/lib/api'

interface Stage { ok: boolean; [k: string]: unknown }

const STAGE_META: Record<string, { name: string; desc: string }> = {
  news: { name: '新闻同步', desc: '快讯累积(CMES 17源 + 调度器每日)' },
  ai_analysis: { name: 'AI 结构化', desc: 'DeepSeek 个股/情绪/事件分析' },
  market_daily: { name: '行情日K', desc: '全市场日K + enriched 因子' },
  lhb: { name: '龙虎榜', desc: '榜单 + 游资席位' },
  models: { name: '模型库', desc: '训练/进化/导入的模型' },
  paper_trading: { name: '模拟交易', desc: '上架模型每日自动运行+交割' },
  followers: { name: '用户跟踪', desc: '前端用户跟踪上架模型' },
}

export function LoopAudit() {
  const q = useQuery({
    queryKey: ['loop-audit'],
    queryFn: () => api.loopAudit<{ full_loop_ready: boolean; stages: Record<string, Stage>; hint: string }>(),
    refetchInterval: 30000,
  })
  const d = q.data
  const unknown = d === undefined   // 没取到数据: 不能显示成"就绪"也不能显示成"待数据"
  const stages = d?.stages ?? {}
  return (
    <div className="flex flex-col h-full">
      <PageHeader title="闭环控制" subtitle="新闻→AI→行情→模型→上架→模拟交易→跟踪 各环节就绪度审计(对齐原产品闭环控制)" />
      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="max-w-3xl mx-auto space-y-4">
          <div className={`rounded-card border p-4 flex items-center gap-3 ${unknown ? 'border-danger/40 bg-danger/5' : d.full_loop_ready ? 'border-emerald-500/40 bg-emerald-500/5' : 'border-warning/40 bg-warning/5'}`}>
            <span className="text-2xl">{unknown ? '❔' : d.full_loop_ready ? '✅' : '⏳'}</span>
            <div>
              <div className="text-sm font-semibold text-foreground">
                {unknown ? (q.isPending ? '正在读取各环节状态…' : '状态未知') : `full_loop_ready = ${String(d.full_loop_ready)}`}
              </div>
              <div className="text-xs text-secondary">
                {unknown
                  ? (q.isPending ? '' : `闭环审计接口读取失败: ${q.error instanceof Error ? q.error.message : '未知错误'}。这不代表链路就绪。`)
                  : d.hint || (d.full_loop_ready ? '全链路就绪, 产品闭环运转中' : '部分环节尚未就绪')}
              </div>
              {!unknown && q.isError && (
                <div className="mt-1 text-[11px] text-warning">最近一次刷新失败, 下面是 {new Date(q.dataUpdatedAt).toLocaleTimeString('zh-CN')} 的数据, 可能已过期。</div>
              )}
            </div>
          </div>
          <div className="space-y-2">
            {Object.entries(STAGE_META).map(([key, meta], i) => {
              const st = stages[key]
              return (
                <div key={key} className="rounded-card border border-border bg-surface p-3.5 flex items-center gap-3">
                  <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-xs font-bold ${st?.ok ? 'bg-emerald-500/15 text-emerald-500' : 'bg-secondary/15 text-muted'}`}>
                    {i + 1}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-sm text-foreground">{meta.name}
                      <span className={`ml-2 text-[10px] px-1.5 py-0.5 rounded ${st?.ok ? 'bg-emerald-500/15 text-emerald-500' : 'bg-warning/15 text-warning'}`}>
                        {unknown ? '未知' : st?.ok ? '就绪' : '待数据'}
                      </span>
                    </div>
                    <div className="text-[11px] text-muted">{meta.desc}</div>
                  </div>
                  <div className="text-[11px] text-secondary font-mono text-right shrink-0">
                    {st && Object.entries(st).filter(([k]) => k !== 'ok').slice(0, 3).map(([k, v]) => (
                      <div key={k}>{k}: {String(v)}</div>
                    ))}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )
}
