
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

/** 净值曲线 SVG(无依赖, 双主题) */
export function Curve({ data, label }: { data: { date: string; equity: number }[]; label: string }) {
  if (!data || data.length < 2) return (
    <div className="text-[11px] text-muted py-4 text-center border border-dashed border-border/50 rounded">{label}: 暂无数据(需回测/运行后生成)</div>
  )
  const W = 320, H = 64, pad = 4
  const vals = data.map(d => d.equity)
  const min = Math.min(...vals), max = Math.max(...vals)
  const rng = max - min || 1
  const pts = data.map((d, i) => {
    const x = pad + (i / (data.length - 1)) * (W - 2 * pad)
    const y = H - pad - ((d.equity - min) / rng) * (H - 2 * pad)
    return `${x.toFixed(1)},${y.toFixed(1)}`
  }).join(' ')
  const up = vals[vals.length - 1] >= vals[0]
  const stroke = up ? 'hsl(0 72% 51%)' : 'hsl(152 60% 40%)'
  const pctv = ((vals[vals.length - 1] / vals[0] - 1) * 100).toFixed(1)
  return (
    <div>
      <div className="flex items-center justify-between text-[11px] mb-0.5">
        <span className="text-secondary">{label}</span>
        <span className={up ? 'text-bull' : 'text-bear'}>{up ? '+' : ''}{pctv}%</span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-16" preserveAspectRatio="none">
        <polyline points={pts} fill="none" stroke={stroke} strokeWidth="1.5" />
      </svg>
    </div>
  )
}

/** 训练记录面板 — 进化过程图形化(运行中实时刷新 + 历史run + 代际曲线) */
export function TrainingRuns() {
  const [sel, setSel] = useState('')
  const runs = useQuery({ queryKey: QK.evolveRuns, queryFn: () => api.evolveRuns(), refetchInterval: 4000 })
  const detail = useQuery({ queryKey: QK.evolveRun(sel), queryFn: () => api.evolveRunDetail(sel),
    enabled: !!sel, refetchInterval: (q) => (q.state.data?.status === 'running' ? 2500 : false) })
  const items = runs.data?.items ?? []
  const d = detail.data

  const allProgress = d?.generations_curve ?? []
  const curve = allProgress.filter(c => !(c as Record<string, unknown>).phase)
  const oosPhase = allProgress.some(c => (c as Record<string, unknown>).phase)
  const summary = (d?.result as Record<string, any> | undefined)?.summary
  return (
    <div className="space-y-3">
      {items.length === 0 ? (
        <div className="text-xs text-secondary py-3 leading-relaxed">
          暂无训练记录。这里只显示点上方「进化训练…」发起的日线遗传搜索, 过程会实时显示。
          外部导入的模型不会出现在训练记录中。
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-[300px_1fr] gap-3">
          <div className="space-y-1 max-h-64 overflow-auto">
            {items.map(r => (
              <button key={r.run_id} onClick={() => setSel(r.run_id)}
                className={`w-full text-left px-2.5 py-1.5 rounded text-xs transition-colors ${sel === r.run_id ? 'bg-accent/10 ring-1 ring-accent/30' : 'hover:bg-base/60'}`}>
                <div className="flex items-center justify-between">
                  <span className="font-mono">{r.started_at?.slice(5, 16).replace('T', ' ')}</span>
                  <span className={r.status === 'running' ? 'text-warning animate-pulse' : r.status === 'done' ? 'text-bull' : 'text-danger'}>
                    {r.status === 'running' ? `跑到第${r.gens_done}代` : r.status === 'done' ? '完成' : '失败'}
                  </span>
                </div>
                <div className="text-[10px] text-secondary mt-0.5">
                  {String((r.params as Record<string, unknown>)?.generations ?? '?')}代×{String((r.params as Record<string, unknown>)?.population ?? '?')} · {((r.params as Record<string, unknown>)?.initial_capital as number ?? 0) / 10000}万
                  {r.best_sharpe != null && <span className="ml-1 text-foreground">best {r.best_sharpe}</span>}
                </div>
              </button>
            ))}
          </div>
          <div>
            {!d ? <div className="text-xs text-secondary py-6 text-center">← 选一次训练查看代际曲线</div> : (
              <div className="space-y-2">
                {d.status === 'running' && curve.length > 0 && (
                  <div className="h-1.5 rounded bg-base overflow-hidden">
                    <div className="h-full bg-accent transition-all" style={{ width: `${curve[curve.length-1].progress_pct}%` }} />
                  </div>
                )}
                {curve.length >= 2 ? (
                  <Curve data={curve.map(c => ({ date: `第${c.generation}代`, equity: c.best_sharpe }))} label="每代最优 Sharpe" />
                ) : <div className="text-xs text-muted py-2">{d.status === 'running' ? '第一代评估中…(每代结束更新曲线)' : '代数不足'}</div>}
                {curve.length >= 2 && (
                  <Curve data={curve.map(c => ({ date: `第${c.generation}代`, equity: c.avg_sharpe }))} label="每代平均 Sharpe(收敛趋势)" />
                )}
                {d.status === 'running' && oosPhase && (
                  <div className="text-xs text-warning">滚动验证中: 头部候选正在样本外(未见数据)重测…</div>
                )}
                {d.error && <div className="text-xs text-danger">错误: {d.error}</div>}
                {summary?.walk_forward && (
                  <div className="text-xs text-secondary">
                    滚动验证: 训练窗最优 Sharpe {summary.best_sharpe} → 样本外 {summary.best_oos_sharpe ?? '—'}
                    <span className="ml-1 text-muted">(按样本外表现重排入库)</span>
                  </div>
                )}
                {d.result && (
                  <div className="text-xs text-secondary">
                    产出模型: {d.result.created.map(c => `${c.name}(sharpe ${c.sharpe})`).join(' · ') || '无'}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
