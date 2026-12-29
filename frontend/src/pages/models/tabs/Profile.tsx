
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api, type LifecycleEvent, type LiveMetrics, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { storage } from '@/lib/storage'
import { DASH, auditActorCN, auditDescriptionCN, capTier, money, paramCN, paramVal, pct, pctDrawdown } from '../shared'

/** 参数里体积巨大、渲染出来只有噪声的块(GBDT 的树、类别映射表) —— 折叠不显示。 */
const BULK_PARAM_KEYS = new Set(['tree_pack', 'cat_map'])

/**
 * 从操作审计事件里找**最早**一次转入试运行的时刻(没有就返回空串)。
 *
 * `trial_started_at` 是后加的字段, 该字段上线前就在 running 里的存量模型全是空串。
 * 只读那个字段的话, 页面会同时显示: 顶部徽标「试运行中」+ 时间线「开始试运行 —」+
 * 下方审计日志白纸黑字「状态 启用→试运行」—— 三处互相打架, 而审计账里那条记录本身
 * 就是答案。events 的 detail 是 Record<string, unknown>, 取值全程收窄, 形状对不上
 * 就当没有, 不 as 断言硬读。
 */
function trialStartFromEvents(events: LifecycleEvent[] | undefined): string {
  let earliest = ''
  for (const e of events ?? []) {
    if (e.action !== 'model_state_change') continue
    const detail = e.detail
    if (!detail || typeof detail !== 'object') continue
    const changes = (detail as { changes?: unknown }).changes
    if (!changes || typeof changes !== 'object') continue
    const st = (changes as { status?: unknown }).status
    if (!Array.isArray(st) || st[1] !== 'running') continue
    if (!earliest || e.ts < earliest) earliest = e.ts
  }
  return earliest
}

export function ProfileTab({ id, m, lm }: { id: string; m: QuantModel; lm?: LiveMetrics | null }) {
  const navigate = useNavigate()
  const detail = useQuery({ queryKey: QK.modelDetail(id), queryFn: () => api.modelDetail(id) })
  const refl = useQuery({ queryKey: QK.modelReflections(id), queryFn: () => api.modelReflections(id) })
  // 阶段2: 操作审计事件(谁在什么时候把它上架/下架/改了状态)
  const lc = useQuery({ queryKey: QK.modelLifecycle(id), queryFn: () => api.modelLifecycle(id) })
  const dt = detail.data
  const genome = dt?.genome ?? m.genome
  const params = (genome.params || {}) as Record<string, unknown>
  const lineage = (dt?.lineage ?? m.lineage ?? {}) as Record<string, any>

  // 「开始试运行」三段取值: 字段 → 审计事件 → 真的没有。第四个元素是"审计事件还在路上",
  // 那时既不能显示「—」(会被读成没有), 也不能显示字段值(它本来就是空的)。
  const trialFromEvents = trialStartFromEvents(lc.data?.events)
  const trial: [string, string, boolean] = m.trial_started_at
    ? [m.trial_started_at, 'trial_started_at(转入 running 时盖章)', false]
    : lc.isLoading
      ? ['', '正在读操作审计事件 —— trial_started_at 为空, 要从审计账里找转试运行那一条', true]
      : trialFromEvents
        ? [trialFromEvents, '来自操作审计事件(trial_started_at 字段为空, 该字段上线前已在试运行): 审计账里最早一条「状态 →试运行」的时间', false]
        : ['', 'trial_started_at 为空且审计账里没有转试运行的记录', false]

  const timeline: [string, string, string, boolean?][] = [
    ['创建(训练产出)', m.created_at, 'created_at'],
    ['开始试运行', trial[0], trial[1], trial[2]],
    ['正式上架', m.listed_at, 'listed_at'],
    ['首笔实盘成交', lm?.first_trade ?? '', 'live_metrics.first_trade'],
    ['最近一笔成交', lm?.last_trade ?? '', 'live_metrics.last_trade'],
    ['记录最后更新', m.updated_at, 'updated_at'],
  ]

  return (
    <div className="space-y-4">
      {/* 生命周期时间线 */}
      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">生命周期时间线</h3>
          <span className="text-[11px] text-secondary">模型自身时间戳 + 操作审计事件</span>
          {lc.data && (
            <span className="ml-auto text-[11px] text-secondary"
              title={lc.data.audit_coverage_note || '审计账的覆盖起点'}>
              审计账 {lc.data.audit_ledger_started} 上线 · 本模型最早记录 <span className="font-mono">{lc.data.audit_since?.slice(0, 10) || DASH}</span>
              {lc.data.model_predates_audit && <span className="ml-1 text-warning">⚠ 该模型早于审计账</span>}
            </span>
          )}
        </div>
        <div className="grid grid-cols-2 gap-2 p-3 text-xs md:grid-cols-3 xl:grid-cols-6">
          {timeline.map(([label, v, why, loading]) => (
            <div key={label} className="rounded border border-border bg-base p-2" title={why}>
              <div className="cursor-help text-[10px] text-secondary">{label}</div>
              <div className="mt-0.5 font-mono text-sm">
                {loading ? <span className="text-secondary">…</span>
                  : v ? v.slice(0, 10) : <span className="text-secondary">{DASH}</span>}
              </div>
              {!loading && v && v.length > 10 && <div className="font-mono text-[10px] text-secondary">{v.slice(11, 19)}</div>}
            </div>
          ))}
        </div>
        {/* 操作审计事件流 */}
        <div className="border-t border-border/50 px-4 py-3">
          <div className="mb-1.5 text-xs font-medium text-foreground">
            操作审计事件
            {lc.data && <span className="ml-2 font-normal text-[11px] text-secondary">
              {lc.data.events.length} 条 · 谁在什么时候改了它的状态
            </span>}
          </div>
          {lc.isLoading ? <div className="py-3 text-center text-xs text-secondary">加载中…</div>
          : lc.isError ? <div className="py-3 text-center text-xs text-secondary">审计事件加载失败</div>
          : !lc.data?.events.length ? (
            <div className="py-3 text-xs text-secondary">
              审计账里没有这个模型的记录。
              {lc.data?.model_predates_audit
                ? `该模型创建于 ${lc.data.model_timestamps.created_at?.slice(0, 10)}, 早于审计账起点 ${lc.data.audit_since?.slice(0, 10) || '(未知)'} —— 更早的状态变更没有留痕, 不代表没发生过。`
                : lc.data?.audit_coverage_note}
            </div>
          ) : (
            <ol className="space-y-1.5">
              {lc.data.events.map((e, i) => (
                <li key={`${e.ts}-${i}`} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  <span className="font-mono text-[11px] text-secondary">{e.ts.slice(0, 16).replace('T', ' ')}</span>
                  <span className="text-foreground" title={e.description !== auditDescriptionCN(e.description) ? e.description : undefined}>{auditDescriptionCN(e.description)}</span>
                  <span className="text-[10px] text-muted" title={`actor=${e.actor} · action=${e.action}`}>{auditActorCN(e.actor)}</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      </section>

      {/* 训练 vs 实盘 */}
      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">训练 vs 实盘</h3>
          <span className="text-[11px] text-secondary">
            两列不是同一把尺子: 训练是回测窗内的模拟撮合, 运行记录来自模拟账本 —— 数值不可直接相减
          </span>
        </div>
        <div className="overflow-x-auto p-3">
          <table className="w-full text-xs">
            <thead className="border-b border-border text-secondary">
              <tr><th className="py-1 text-left">指标</th><th className="text-right">训练(回测)</th><th className="text-right">实盘(运行)</th></tr>
            </thead>
            <tbody>
              {([
                ['夏普', m.metrics.sharpe.toFixed(2), DASH, '实盘夏普后端没算, 不用训练值冒充'],
                ['总收益', pct(m.metrics.total_return), lm?.has_live ? pct(lm.total_return) : DASH, ''],
                ['年化', pct(m.metrics.annual_return), DASH, '实盘运行时间太短, 后端不年化 —— 不外推'],
                ['最大回撤', pctDrawdown(m.metrics.max_drawdown), lm?.has_live ? pctDrawdown(lm.max_drawdown) : DASH, '两边符号约定不同, 展示边界统一成幅度'],
                ['胜率', pct(m.metrics.win_rate), lm?.has_live ? pct(lm.win_rate) : DASH, ''],
                ['交易数', String(m.metrics.n_trades), lm?.has_live ? String(lm.n_trades) : DASH, '训练=回测成交笔数, 实盘=有已实现盈亏的平仓笔数'],
              ] as [string, string, string, string][]).map(([k, a, b, why]) => (
                <tr key={k} className="border-t border-border/30">
                  <td className="py-1" title={why}>{k}{why && <span className="ml-1 cursor-help text-secondary">ⓘ</span>}</td>
                  <td className="text-right font-mono">{a}</td>
                  <td className="text-right font-mono">{b}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 成本口径差(逐字迁自 Models.tsx) */}
      {m.cost_caliber && (
        <section className="rounded-card border border-border bg-surface p-3 text-[11px] leading-relaxed text-secondary"
          title={`训练指标为${m.cost_caliber.backtest_label}口径。实盘模拟盘另计预估冲击成本, 单边更高; 持有期越短往返越多、差距被放大。这是口径差的估算, 不是策略优劣判断。`}>
          <span className="mr-1.5 rounded bg-amber-500/15 px-1 text-amber-800 dark:text-amber-400">口径</span>
          {m.cost_caliber.backtest_label} {m.cost_caliber.backtest_bp[0]}/{m.cost_caliber.backtest_bp[1]}bp
          {' · 实盘 '}{m.cost_caliber.live_bp[0]}/{m.cost_caliber.live_bp[1]}bp
          {' · 持有约'}{m.cost_caliber.hold_days}日 →{' '}
          <span className="text-amber-800 dark:text-amber-400">实盘口径年化约低 {m.cost_caliber.annual_gap_pp}pp</span>
        </section>
      )}

      {/* 进化谱系(逐字迁自 Models.tsx) */}
      {(m.source === 'evolution' || Object.keys(lineage).length > 0) && (
        <section className="rounded-card border border-border bg-surface p-3 text-[11px]">
          <div className="mb-1.5 font-medium text-foreground">进化谱系 / 训练档案</div>
          <div className="grid grid-cols-2 gap-2 text-secondary md:grid-cols-4">
            <div>基座策略<div className="text-foreground">{lineage.base_strategy_name || genome.strategy_id || DASH}</div></div>
            <div>迭代次数<div className="text-foreground">{lineage.iterations ?? m.metrics.n_trials ?? DASH} 次</div></div>
            <div>代数×种群<div className="text-foreground">{lineage.generations ?? DASH}×{lineage.population ?? DASH}</div></div>
            <div>资金档<div className="text-foreground">{capTier(lineage.capital_tier ?? m.initial_capital)}</div></div>
          </div>

          {lineage.walk_forward && (
            <div className="mt-1 grid grid-cols-2 gap-2 border-t border-border/40 pt-1 text-secondary md:grid-cols-4">
              <div>训练窗 Sharpe<div className="text-foreground">{lineage.train_sharpe ?? DASH}</div></div>
              <div>样本外 Sharpe<div className="text-foreground">{lineage.oos_sharpe ?? DASH}</div></div>
              <div>样本外收益<div className="text-foreground">{lineage.oos_return != null ? (lineage.oos_return * 100).toFixed(1) + '%' : DASH}</div></div>
              {lineage.max_dd_window && (
                <div>最大回撤段<div className="text-danger">{lineage.max_dd_window.peak_date?.slice(5)}→{lineage.max_dd_window.trough_date?.slice(5)} ({(lineage.max_dd_window.drawdown * 100).toFixed(1)}%)</div></div>
              )}
            </div>
          )}
          <div className="mt-1.5 flex flex-wrap gap-x-6 gap-y-1 border-t border-border/40 pt-1.5 text-secondary">
            <span>训练数据窗口 <span className="text-foreground">{m.window?.start || DASH} ~ {m.window?.end || DASH}</span></span>
            <span>资金档 <span className="text-foreground">{capTier(m.initial_capital)}</span></span>
            <span>本金 <span className="text-foreground">{money(m.initial_capital)}</span></span>
          </div>
        </section>
      )}

      {/* 神经网络组合模型专属(bar级CNN, 逐字迁自 Models.tsx) */}
      {params.model_kind === 'bar_nn_portfolio' && (
        <section className="rounded-card border border-fuchsia-500/20 bg-fuchsia-500/5 p-3 text-[11px]">
          <div className="font-medium text-foreground">神经网络组合模型(bar级1D-CNN)</div>
          {/* 排名阈值由模型提供。 */}
          <div className="mt-1 text-foreground">
            缓冲带 进top{String(params.in_rank ?? DASH)} / 出top{String(params.out_rank ?? DASH)}
          </div>
          <div className="text-secondary">{String(params.form || '')}</div>
          <div className="text-secondary">组合调仓规则由模型配置。</div>
          <button onClick={() => navigate('/decision-lens?tab=structure')} className="text-accent hover:underline">→ 决策透视看研究全景/神经元决策</button>
        </section>
      )}

      {/* 基因参数(逐字迁自 Models.tsx, 大块参数仍然过滤掉) */}
      <details className="rounded-card border border-border bg-surface p-3 text-[11px]" open>
        {/* 计数必须和下面**实际渲染出来的条目**对齐: 固定 3 项(持有天数/最大持仓/止损,
            来自 genome 而不是 params) + params 里没被 BULK_PARAM_KEYS 折叠掉的。
            仅计入实际渲染的条目。 */}
        <summary className="cursor-pointer font-medium text-foreground">
          基因参数({3 + Object.keys(params).filter(k => !BULK_PARAM_KEYS.has(k)).length} 项)
        </summary>
        <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-secondary md:grid-cols-3">
          <div>持有天数<span className="ml-1 text-foreground">{genome.holding_days}</span></div>
          <div>最大持仓<span className="ml-1 text-foreground">{genome.max_positions}</span></div>
          <div>止损<span className="ml-1 text-foreground">{genome.stop_loss != null ? (genome.stop_loss * 100).toFixed(1) + '%' : DASH}</span></div>
          {Object.entries(params).filter(([k]) => !BULK_PARAM_KEYS.has(k)).map(([k, v]) => (
            <div key={k} className="truncate" title={`${paramCN(k)}: ${paramVal(k, v)}`}>{paramCN(k)}<span className="ml-1 text-foreground">{paramVal(k, v)}</span></div>
          ))}
        </div>
        {Object.keys(params).some(k => BULK_PARAM_KEYS.has(k)) && (
          <div className="mt-1.5 text-[10px] text-secondary">
            已折叠体积过大的结构化参数({Object.keys(params).filter(k => BULK_PARAM_KEYS.has(k)).join(' / ')}) —— 渲染出来只有噪声
          </div>
        )}
      </details>

      {/* 模型复盘(队列#11: 从交割学教训) */}
      {refl.data?.items?.[0] && (
        <section className="rounded-card border border-border bg-surface p-3 text-[11px]">
          <div className="font-medium text-foreground">
            最近复盘 <span className="text-[10px] text-secondary">
              胜率{refl.data.items[0].win_rate}% · {refl.data.items[0].trades}笔 · 均{refl.data.items[0].avg_pnl_pct}%
            </span>
          </div>
          {refl.data.items[0].lessons.map((l, i) => <div key={i} className="text-secondary">• {l}</div>)}
        </section>
      )}

      {/* 备注: 存量数据里有「回测失败: unknown strategy: …」这种后端原样落库的英文报错,
          不改数据, 在渲染边界补一句中文说明, 原文照旧可见(排查时要靠它)。 */}
      {m.note && (m.note.startsWith('回测失败') ? (
        <section className="rounded-card border border-warning/40 bg-warning/5 p-3 text-[11px]">
          <div className="mb-1 font-medium text-foreground">备注</div>
          <div className="text-secondary">
            <span className="mr-1 text-warning">⚠</span>
            {m.note.includes('unknown strategy')
              ? '该策略类型没有回测器, 训练指标来自训练时的统计而非回测; 原始记录: '
              : '回测没有成功, 训练指标来自训练时的统计而非回测; 原始记录: '}
            <span className="font-mono text-[10px]">{m.note}</span>
          </div>
        </section>
      ) : (
        <section className="rounded-card border border-border bg-surface p-3 text-[11px] text-secondary">
          <div className="mb-1 font-medium text-foreground">备注</div>
          {m.note}
        </section>
      ))}

      {/* 回测入口(计划项): 带模型参数跳到策略回测页复现/调参 */}
      {genome.strategy_id && params.engine !== 'intraday_engine' && (
        <button
          onClick={() => {
            const prev = storage.strategyBacktestLast.get(null)
            storage.strategyBacktestLast.set({
              ...(prev || { symbols: '', start: '', end: '', matching: 'close_t', entryFill: 'open_t+1',
                            exitFill: 'open_t+1', fees: '', slippage: '', maxExposure: '',
                            positionSizing: 'equal', mode: 'position', result: null }),
              selectedStrategy: genome.strategy_id,
              params,
              holdingDays: String(genome.holding_days ?? ''),
              maxPositions: String(genome.max_positions ?? ''),
              initialCapital: String(m.initial_capital ?? ''),
              result: null,
            } as any)
            navigate('/backtest')
          }}
          className="h-9 w-full rounded-btn border border-accent/40 bg-accent/10 text-xs text-accent transition-colors hover:bg-accent/20"
        >
          ⚗ 用此模型参数去回测(策略回测页复现/调参)
        </button>
      )}
    </div>
  )
}
