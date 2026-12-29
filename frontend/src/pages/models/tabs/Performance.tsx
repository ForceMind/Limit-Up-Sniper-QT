/**
 * 业绩页签(阶段2): 逐日盯市权益曲线 + 阶段表现 + 月度收益柱 + 训练回测净值 + 已清仓单笔盈亏分布。
 *
 * 阶段2 起主曲线换成 `/runtime` 的 `equity.curve` —— **逐日盯市权益, 含持仓浮动盈亏**,
 * 由 equity_snapshot 每交易日 16:20 落盘。阶段1 用的 `/detail` 的 `run_curve` 是按
 * 已实现盈亏累加的阶梯线, 两者差得很远, 现在降级成折叠对照而不是主图。
 *
 * 阶段表现表里"市场同期/超额"只有「上架以来」一行有值 —— 后端 benchmark 只算了
 * 全窗口那一个数, 短区间没有对应值, 那两格显示「—」+ 原因, **不拿全窗口的数冒充**。
 */
import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { EquityCurveChart } from '@/components/models/EquityCurveChart'
import { MonthlyBars } from '@/components/models/MonthlyBars'
import { PnlHistogram } from '@/components/models/PnlHistogram'
import { closedStats } from '@/components/models/ClosedPositionsTable'
import { api, type ModelRuntimeResp, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { DASH, Dash, ExcessCell, money2, pct, pctDrawdown, pnlClass, signMoney, signPct } from '../shared'

export const RUN_CURVE_CALIBER =
  '按已实现盈亏逐日累加, 不含持仓浮动盈亏'
const RUN_CURVE_CALIBER_SHORT = '只算卖出兑现的部分'
const EQUITY_CALIBER =
  '逐日盯市权益(含持仓浮动盈亏), 由 equity_snapshot 每交易日 16:20 落盘'

export function PerformanceTab({ id, m }: { id: string; m: QuantModel }) {
  const detail = useQuery({ queryKey: QK.modelDetail(id), queryFn: () => api.modelDetail(id) })
  const closed = useQuery({ queryKey: QK.modelClosed(id), queryFn: () => api.modelClosedPositions(id) })
  // decisions: 200 与 Decisions.tsx 同参(共用查询键, 见那边注释); 本页不用决策明细
  const rt = useQuery({ queryKey: QK.modelRuntime(id), queryFn: () => api.modelRuntime(id, { equity_points: 400, decisions: 200 }) })

  /** 逐日盯市权益 → 曲线组件的 {date, equity} 形状 */
  const equityCurve = useMemo(
    () => (rt.data?.equity.curve ?? []).map(pt => ({ date: pt.date, equity: pt.total })),
    [rt.data])
  const eq = rt.data?.equity
  const runCurve = detail.data?.run_curve ?? []
  const btCurve = detail.data?.backtest_curve ?? []
  const cycles = useMemo(() => closed.data?.items ?? [], [closed.data])
  const stats = closedStats(cycles)

  return (
    <div className="space-y-4">
      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">净值走势</h3>
          <span className="text-[11px] text-secondary">{EQUITY_CALIBER}</span>
          {eq && eq.cost_fallback_days > 0 && (
            <span className="text-[11px] text-warning"
              title="这些天有持仓没取到最新价, 权益按成本价顶替 —— 那几天的点偏保守">
              ⚠ {eq.cost_fallback_days} 天按成本价估值
            </span>
          )}
        </div>
        <div className="p-3">
          {rt.isLoading
            ? <div className="py-10 text-center text-xs text-secondary">加载中…</div>
            : rt.isError
            ? <div className="py-10 text-center text-xs text-danger">运行数据加载失败, 不代表没有权益快照 —— 刷新重试</div>
            : <EquityCurveChart data={equityCurve} initial={m.initial_capital}
                emptyHint="该模型还没有逐日权益快照(equity_snapshot 每交易日 16:20 落盘, 需要至少 2 个交易日)" />}
          {/* 旧阶梯线降级成对照: 两条口径差得很远, 摆在一起才看得出浮动盈亏的影响 */}
          <details className="mt-2">
            <summary className="cursor-pointer text-[11px] text-secondary">
              对照: 已实现盈亏阶梯线({RUN_CURVE_CALIBER_SHORT})
            </summary>
            <div className="mt-2">
              <EquityCurveChart data={runCurve} initial={m.initial_capital} height={200}
                emptyHint="该模型还没有产生已实现盈亏(没有卖出成交)" />
            </div>
          </details>
        </div>
      </section>

      <PeriodTable rt={rt.data} loading={rt.isLoading} error={rt.isError} />

      {/* 月度收益: 与上方净值走势同一条 equity.curve 推导, 不另取数 */}
      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">月度收益</h3>
          <span className="text-[11px] text-secondary">月末盯市权益 ÷ 上月末 − 1; 首月以首个快照为基</span>
        </div>
        <div className="p-3">
          {rt.isLoading
            ? <div className="py-10 text-center text-xs text-secondary">加载中…</div>
            : rt.isError
            ? <div className="py-10 text-center text-xs text-danger">运行数据加载失败, 不代表没有权益快照 —— 刷新重试</div>
            : <MonthlyBars curve={rt.data?.equity.curve ?? []}
                emptyHint="没有足够的逐日权益快照, 画不出月度收益" />}
        </div>
      </section>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">训练回测净值</h3>
          <span className="text-[11px] text-secondary">
            训练窗 {m.window?.start || DASH} ~ {m.window?.end || DASH} · 与上方运行曲线是两套口径, 不可直接比较
          </span>
        </div>
        <div className="p-3">
          {detail.isLoading
            ? <div className="py-10 text-center text-xs text-secondary">加载中…</div>
            : detail.isError
            ? <div className="py-10 text-center text-xs text-danger">训练回测数据加载失败, 不代表没有曲线 —— 刷新重试</div>
            : <EquityCurveChart data={btCurve} initial={btCurve[0]?.equity} height={240}
                emptyHint="该模型没有回测净值曲线(未回测 / 训练路径不产出曲线)" />}
        </div>
      </section>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">单笔盈亏分布</h3>
          <span className="text-[11px] text-secondary">按完整周期(建仓→全部卖出)的净盈亏统计, 数据源 /closed_positions</span>
        </div>
        <div className="p-3">
          {closed.isLoading ? <div className="py-8 text-center text-xs text-secondary">加载中…</div>
          : closed.isError ? <div className="py-8 text-center text-xs text-danger">已清仓数据加载失败, 不代表没有记录 —— 刷新重试</div>
          : (
            <>
              <PnlHistogram values={cycles.map(c => c.net_pnl)} />
              {stats && (
                <div className="mt-3 grid grid-cols-2 gap-2 text-xs md:grid-cols-3 xl:grid-cols-5">
                  <Stat label="完整周期" value={`${stats.n} 次`} sub={`${stats.wins} 盈 / ${stats.losses} 亏`} />
                  <Stat label="周期胜率" value={pct(stats.winRate)} />
                  <Stat label="盈亏比" value={stats.plRatio != null ? stats.plRatio.toFixed(2) : DASH}
                    sub={`均盈 ${money2(stats.avgWin)} / 均亏 ${money2(stats.avgLoss)}`}
                    title="平均盈利 ÷ |平均亏损|; 没有亏损周期时算不出, 显示「—」" />
                  <Stat label="平均持有" value={stats.avgHold != null ? `${stats.avgHold.toFixed(1)} 个交易日` : DASH}
                    sub={`覆盖 ${stats.holdCoverage}`}
                    title="后端 holding_days 是交易日, 历史脏日期算不出的那几条为 null, 不计入均值" />
                  <Stat label="周期净盈亏合计" value={signMoney(stats.netSum)} cls={pnlClass(stats.netSum)}
                    title="Σ(卖出额 − 买入额 − 费用)" />
                </div>
              )}
            </>
          )}
        </div>
      </section>
    </div>
  )
}

function Stat({ label, value, sub, cls = 'text-foreground', title }: {
  label: string; value: string; sub?: string; cls?: string; title?: string
}) {
  return (
    <div className="rounded border border-border bg-base p-2" title={title}>
      <div className={`text-[10px] text-secondary ${title ? 'cursor-help' : ''}`}>{label}</div>
      <div className={`mt-0.5 font-mono text-sm font-semibold ${cls}`}>{value}</div>
      {sub && <div className="text-[10px] text-secondary">{sub}</div>}
    </div>
  )
}

/** 区间切片: 按自然日回切, **起点取窗口首点之前的那一个快照** ——
 *  否则"近1周"会把窗口第一天当成基准, 少算了那一天的涨跌。 */
function sliceByDays(curve: { date: string; total: number }[], asOf: string, days: number) {
  if (curve.length < 2) return curve
  const d = new Date(asOf.slice(0, 10))
  if (isNaN(d.getTime())) return curve
  d.setDate(d.getDate() - days)
  const cut = d.toISOString().slice(0, 10)
  const i = curve.findIndex(p => p.date.slice(0, 10) >= cut)
  if (i <= 0) return curve            // 整条都在窗口内(或找不到) → 用全量
  return curve.slice(i - 1)
}

/** 区间内相对**区间内峰值**的最大回撤(正数, 显示用幅度) */
function drawdownOf(seg: { total: number }[]): number | null {
  if (seg.length < 2) return null
  let peak = -Infinity, mdd = 0
  for (const p of seg) {
    peak = Math.max(peak, p.total)
    if (peak > 0) mdd = Math.min(mdd, p.total / peak - 1)
  }
  return Math.abs(mdd)
}

/**
 * 阶段表现 —— 模型收益按区间重算, **市场同期/超额只有「上架以来」一行有值**。
 * 后端 benchmark 只算了全窗口那一个数, 短区间没有对应值; 那两格显示「—」并说明原因,
 * 不拿全窗口的数往短区间里填(那会让"近1周跑赢大盘"变成一句假话)。
 */
function PeriodTable({ rt, loading, error }: { rt?: ModelRuntimeResp; loading: boolean; error?: boolean }) {
  const rows = useMemo(() => {
    const curve = rt?.equity.curve ?? []
    const asOf = rt?.as_of || curve[curve.length - 1]?.date || ''
    if (curve.length < 2 || !asOf) return []
    const defs: [string, number | null][] = [['近1周', 7], ['近1月', 30], ['上架以来', null]]
    return defs.map(([label, days]) => {
      const seg = days == null ? curve : sliceByDays(curve, asOf, days)
      const first = seg[0]?.total, last = seg[seg.length - 1]?.total
      // 「上架以来」直接用 live_metrics.total_return(相对**初始本金**), 与页头 KPI
      // 同一个数 —— 曲线首点是首个快照日的权益, 那时已经有盈亏了, 拿它当基数会得出

      // 短区间没有这种"官方值", 只能用曲线比值, 口径差异写在表头说明里。
      const ret = days == null
        ? (rt?.live_metrics?.has_live ? rt.live_metrics.total_return : null)
        : (seg.length >= 2 && first > 0 ? last / first - 1 : null)
      return {
        label, days,
        span: seg.length >= 2 ? `${seg[0].date.slice(0, 10)} → ${seg[seg.length - 1].date.slice(0, 10)} · ${seg.length} 点` : '点数不足',
        ret, mdd: drawdownOf(seg),
      }
    })
  }, [rt])

  return (
    <section className="rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
        <h3 className="text-sm font-semibold text-foreground">阶段表现</h3>
        <span className="text-[11px] text-secondary">
          「上架以来」= 累计盈亏 ÷ 初始本金(与上方 KPI 同一个数);
          短区间 = 区间末点权益 ÷ 区间起点权益 − 1(起点取窗口首点之前的那一个快照)
        </span>
      </div>
      <div className="overflow-x-auto p-3">
        {loading ? <div className="py-6 text-center text-xs text-secondary">加载中…</div>
        : error ? <div className="py-6 text-center text-xs text-danger">运行数据加载失败, 阶段表现算不出来 —— 刷新重试</div>
        : rows.length === 0 ? <div className="py-6 text-center text-xs text-secondary">
            没有足够的逐日权益快照(至少 2 个交易日), 算不出区间表现</div>
        : (
          <table className="w-full text-sm">
            <thead className="border-b border-border text-xs text-secondary">
              <tr>
                <th className="px-2 py-1.5 text-left">区间</th>
                <th className="px-2 text-right">模型收益</th>
                <th className="px-2 text-right">市场同期</th>
                <th className="px-2 text-right">超额</th>
                <th className="px-2 text-right">区间最大回撤</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => {
                const whole = r.days == null            // 只有全窗口那行有基准
                const b = rt?.benchmark
                return (
                  <tr key={r.label} className="border-t border-border/40">
                    <td className="px-2 py-1.5">
                      <div className="text-foreground">{r.label}</div>
                      <div className="text-[11px] text-secondary">{r.span}</div>
                    </td>
                    <td className={`px-2 text-right font-mono ${r.ret != null ? pnlClass(r.ret) : ''}`}>
                      {r.ret != null ? signPct(r.ret) : <Dash why="区间内快照不足 2 个交易日" />}
                    </td>
                    <td className="px-2 text-right font-mono text-secondary">
                      {whole
                        ? (b?.market_return != null ? signPct(b.market_return)
                            : <Dash why={b?.reason || '同期市场基准不可用'} />)
                        : <Dash why="后端 benchmark 只算了全窗口的同期市场, 短区间没有对应值 —— 不拿全窗口的数冒充" />}
                    </td>
                    <td className="px-2 text-right">
                      {whole ? <ExcessCell b={b} />
                        : <Dash why="同上: 短区间没有对应的超额" />}
                    </td>
                    <td className="px-2 text-right font-mono text-secondary">
                      {r.mdd != null ? pctDrawdown(r.mdd) : <Dash why="区间内快照不足" />}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  )
}
