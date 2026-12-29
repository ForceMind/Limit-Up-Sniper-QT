import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { InfoPopover } from '@/components/InfoPopover'
import { LiveMarketScorePanel } from '@/components/LiveMarketScorePanel'
import { PageHeader } from '@/components/PageHeader'
import { QueryFailure } from '@/components/QueryState'
import { api } from '@/lib/api'
import { echarts, type EChartsInstance } from '@/lib/echartsSetup'
import {
  GBDT_PREFIX, buildNetworkOptions, capitalText, gbdtOptions, networkOfModel, resolveSelection,
  selectionVisible, structureModelOptions, type NnNetwork,
} from '@/lib/nnNetworkGroups'

const PAGE = 60

interface DecisionRec {
  id: string; ts: string; model_id: string; model_name: string; model_kind: string
  code: string; sig_ts: string; sig_title: string; sig_category: string
  /** 股票名: 后端 heal_names 在读取时按维表补(流水本身只记 code, 历史记录也能显示) */
  name?: string
  decision: string; reason: string; score?: number; threshold?: number
  features?: Record<string, unknown>; thresholds?: Record<string, number>
  feature_labels?: Record<string, string>
  price?: number; qty?: number

  executed?: boolean | null
  held_actual?: boolean | null
  not_filled_reason?: string
}
interface ExplainResp {
  record: DecisionRec
  explain?: { per_tree: number[]; raw_sum: number; score: number; threshold: number
    vector: Record<string, number | null> }
  explain_error?: string
}
interface TreeNode { leaf_value?: number; split_feature?: number; decision_type?: string
  threshold?: number | string; left_child?: TreeNode; right_child?: TreeNode }
interface StructResp {
  kind: string; name: string; n_trees?: number; features?: string[]
  score_threshold?: number; trained_at?: string; trees?: TreeNode[]
  params?: Record<string, unknown>; strategy_id?: string; max_positions?: number
  feature_labels?: Record<string, string>
  available?: boolean
  params_total?: number; layers?: { name: string; desc: string }[]
  results?: { test_ic: Record<string, number>; test_ic_mean: number
    baseline_lgb_ic_mean: number; train_samples: number }
  note?: string
  // nn_research_full 研究看板
  updated_at?: string; scores_kind?: string
  overview?: { data: string; model: string; form: string }
  ic_compare?: { name: string; ic: number; note: string }[]
  form_evolution?: { form: string; y2023: number; y2024: number; y2025: number
    y2026: number; note: string }[]
  final_ann_by_year?: Record<string, number>
  equity_curve?: { date: string; equity: number }[]
  notes?: string[]
}
interface NeuronStock {
  symbol: string; score: number; kline: number[]; saliency: number[]
  activations: Record<string, number[][]>
  node_act?: Record<string, number[]>
  score_series: { dates: string[]; raw: number[]; ema: number[] }
}
interface NeuronsResp {
  as_of?: string; note?: string; stocks: NeuronStock[]
  graph?: { layers: [string, number][]; edges: [number, number, number, number, number][] }
}
interface NnDailyTarget { sym: string; name?: string; rank?: number; ema_score?: number; fwd5_pct?: number }
interface NnDailyDay {
  date: string; scorable: number; skipped?: boolean
  targets?: NnDailyTarget[]; day_buys?: string[]; day_sells?: string[]
  fwd5_avg_pct?: number; fwd5_n?: number
}
interface NnDailyEquity { date: string; nav: number; day_ret_pct?: number }
interface NnDailyResp {
  start?: string; end?: string; note?: string; days: NnDailyDay[]
  equity?: NnDailyEquity[]; total_ret_pct?: number
}

/** 网络全景图 option: 点=神经元(亮度=当前股票激活), 线=权重连接(粗=强)。 */
function buildNetworkOption(graph: NonNullable<NeuronsResp['graph']>, stock: NeuronStock, phase: number): EChartsOption {
  const nodes: object[] = []
  const lastLayer = graph.layers.length - 1
  graph.layers.forEach(([name, n], li) => {
    const acts = name === 'out' ? [Math.abs(stock.score)] : (stock.node_act?.[name] ?? [])
    const maxA = Math.max(...acts, 1e-6)
    for (let i = 0; i < n; i++) {
      const a = (acts[i] ?? 0) / maxA
      const lit = li < phase                     // 逐层点亮动画: 信号从左向右传播
      nodes.push({
        id: `${li}-${i}`, x: li * 100, y: n === 1 ? 50 : (i / (n - 1)) * 100,
        symbolSize: li === lastLayer ? (lit ? 14 : 8) : lit ? Math.max(3, 3 + a * 7) : 3,
        itemStyle: { color: lit ? `rgba(239,68,68,${0.15 + a * 0.85})` : 'rgba(148,163,184,0.25)' },
        label: { show: false },
      })
    }
  })
  const maxW = Math.max(...graph.edges.map(e => e[4]), 1e-6)
  const links = graph.edges.map(e => ({
    source: `${e[0]}-${e[1]}`, target: `${e[2]}-${e[3]}`,
    lineStyle: { width: 0.3 + (e[4] / maxW) * 1.2, opacity: 0.12 + (e[4] / maxW) * 0.25, color: '#94a3b8' },
  }))
  return {
    graphic: graph.layers.map(([name], i) => ({
      type: 'text', left: `${4 + i * 90 / Math.max(1, lastLayer)}%`, top: 4,
      style: { text: name, fontSize: 10, fill: '#94a3b8' },
    })),
    series: [{ type: 'graph', layout: 'none', data: nodes, links, top: 24, bottom: 8, left: 24, right: 24, silent: true }],
  }
}

function saliencyDigest(samples: number[]): string {
  if (!samples.length) return '暂无关注度数据'
  const peak = samples.reduce((index, value, i) => value > samples[index] ? i : index, 0)
  return `关注度峰值位于样本的第 ${peak + 1} 个时点（共 ${samples.length} 个）`
}

const DECISION_BADGE: Record<string, string> = {
  bought: 'bg-red-500/10 text-red-500', rejected: 'bg-surface text-secondary ring-1 ring-border/40',
  stale: 'bg-warning/10 text-warning',

  hold: 'bg-sky-500/10 text-sky-500', sold: 'bg-emerald-500/10 text-emerald-500',
}
const DECISION_TEXT: Record<string, string> = {
  bought: '买入', rejected: '拒绝', stale: '超时', hold: '持有', sold: '卖出',
}


function buyDetail(r: DecisionRec): string {
  if (r.decision !== 'bought') return r.reason
  const qty = Number.isFinite(r.qty as number) ? r.qty : null
  const price = Number.isFinite(r.price as number) ? r.price : null
  if (qty != null && price != null) return `${qty}股@${price}`
  if (price != null) return `@${price}${r.reason ? ` · ${r.reason}` : ''}`
  return r.reason || '—'
}

function Chart({ option, height }: { option: EChartsOption; height: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const inst = useRef<EChartsInstance | null>(null)
  useEffect(() => {
    if (!ref.current) return
    inst.current = echarts.init(ref.current)
    const onR = () => inst.current?.resize()
    window.addEventListener('resize', onR)
    return () => { window.removeEventListener('resize', onR); inst.current?.dispose(); inst.current = null }
  }, [])
  useEffect(() => { inst.current?.setOption(option, true) }, [option])   // 复用实例平滑更新(动画帧不闪)
  return <div ref={ref} style={{ height }} className="w-full" />
}

function treeToEcharts(node: TreeNode, feats: string[], labels?: Record<string, string>): object {
  if (node.leaf_value !== undefined) {
    const v = node.leaf_value
    return { name: (v > 0 ? '+' : '') + v.toFixed(3),
      itemStyle: { color: v > 0 ? '#ef4444' : '#22c55e' }, value: v }
  }
  const f = feats[node.split_feature ?? 0] ?? `f${node.split_feature}`
  const thr = typeof node.threshold === 'number' ? node.threshold.toFixed(3) : String(node.threshold)
  return {
    name: `${labels?.[f] ?? f} ${node.decision_type === '==' ? '∈' : '≤'} ${thr}`,
    children: [
      node.left_child ? treeToEcharts(node.left_child, feats, labels) : {},
      node.right_child ? treeToEcharts(node.right_child, feats, labels) : {},
    ],
  }
}

export function DecisionLens() {
  const [tab, setTab] = useState<'flow' | 'explain' | 'structure' | 'scores' | 'model_scores'>('flow')
  const [page, setPage] = useState(0)
  const [filterDec, setFilterDec] = useState('')

  const [filterDate, setFilterDate] = useState(() => new Date().toLocaleDateString('sv-SE'))
  const [filterModel, setFilterModel] = useState('')
  const [recId, setRecId] = useState('')
  const [structModel, setStructModel] = useState('')
  const [treeIdx, setTreeIdx] = useState(0)

  const [scoresModelRaw, setScoresModel] = useState('')
  const [showArchivedScores, setShowArchivedScores] = useState(false)
  const [scoresDate, setScoresDate] = useState('')
  const [scoresQ, setScoresQ] = useState('')
  const [scoresPage, setScoresPage] = useState(0)
  const SCORES_PAGE = 100

  const flow = useQuery({
    queryKey: ['dec-flow', page, filterDec, filterDate, filterModel], enabled: tab === 'flow',
    queryFn: async () => {
      const p = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
      if (filterDec) p.set('decision', filterDec)
      if (filterDate) p.set('date', filterDate)
      if (filterModel) p.set('model_id', filterModel)
      return api.decisions<{ items: DecisionRec[]; total: number }>(p)
    },
  })

  // 指标按后端实际出现过的 decision 取值动态给('total'恒可选) —— 不再硬编码

  const [dailyMetric, setDailyMetric] = useState('total')
  const flowDaily = useQuery({
    queryKey: ['dec-daily'], enabled: tab === 'flow',
    queryFn: () => api.decisionsDaily<{
      days: string[]
      models: { model_id: string; name: string; kind: string; total: number[]
        by_decision: Record<string, number[]> }[]
    }>(30),
  })
  const DECISION_METRIC_LABEL: Record<string, string> = {
    bought: '买入', sold: '卖出', hold: '持有', rejected: '拒绝', stale: '超时',
  }
  const explain = useQuery({
    queryKey: ['dec-explain', recId], enabled: tab === 'explain' && !!recId,
    queryFn: () => api.decisionExplain<ExplainResp>(recId),
  })
  const [neuronIdx, setNeuronIdx] = useState(0)
  const [neuronDate, setNeuronDate] = useState('')
  const [netPhase, setNetPhase] = useState(0)
  const [replayKey, setReplayKey] = useState(0)
  const models = useQuery({ queryKey: ['dec-models'], enabled: tab === 'structure' || tab === 'model_scores' || tab === 'flow', queryFn: () => api.models() })

  const nnNets = useQuery({
    queryKey: ['dec-nn-networks'], enabled: tab === 'model_scores',
    queryFn: () => api.nnNetworks<{ networks: NnNetwork[] }>(),
  })
  const allModels = models.data?.models ?? []
  const netOptions = buildNetworkOptions(nnNets.data?.networks ?? [], allModels, showArchivedScores)
  const gbdtList = gbdtOptions(allModels, showArchivedScores)
  const scoresModel = selectionVisible(scoresModelRaw, netOptions, gbdtList) ? scoresModelRaw : ''
  const scoresNet = networkOfModel(scoresModel, netOptions)

  const decModels = useQuery({
    queryKey: ['dec-model-list'], enabled: tab === 'flow',
    queryFn: () => api.decisionModels<{ items: { model_id: string; model_name: string; n: number; last_date: string }[] }>(),
  })

  const isNNModel = structModel === 'bar_nn'
    || (models.data?.models ?? []).some(m => m.id === structModel && m.source === 'nn')
  const neurons = useQuery({
    queryKey: ['nn-neurons', neuronDate], enabled: tab === 'structure' && isNNModel,
    queryFn: () => api.nnNeurons<NeuronsResp>(neuronDate || undefined),
  })
  const neuronDates = useQuery({
    queryKey: ['nn-neuron-dates'], enabled: tab === 'structure' && isNNModel,
    queryFn: async () => {
      try { return await api.nnNeuronsDates<{ dates: string[] }>() } catch { return { dates: [] } }
    },
  })
  // 模型接入方提供的每日分析回放。
  const [dailyOpen, setDailyOpen] = useState('')
  const dailyHist = useQuery({
    queryKey: ['nn-daily-history'], enabled: tab === 'structure' && isNNModel,
    queryFn: async () => {
      try { return await api.nnDailyHistory<NnDailyResp>() } catch { return { days: [] } as NnDailyResp }
    },
  })
  // 逐层点亮动画: 切股票/切日期/点重播 → 从全暗开始逐层传播(常规态→点亮态)
  useEffect(() => {
    let p = -1
    const t = setInterval(() => { p += 1; setNetPhase(p); if (p >= (neurons.data?.graph?.layers.length ?? 0)) clearInterval(t) }, 300)
    return () => clearInterval(t)
  }, [neuronIdx, neuronDate, replayKey, neurons.data])
  const struct = useQuery({
    queryKey: ['dec-struct', structModel], enabled: tab === 'structure' && !!structModel,
    queryFn: () => api.modelStructure<StructResp>(structModel),
  })

  // 「全市场打分」只看网络本身, 这里挑具体模型看它自己的打分/候选)。
  const isGbdtScoresModel = (models.data?.models ?? []).some(m => m.id === scoresModel && m.source === 'gbdt')
  const scoresDates = useQuery({
    queryKey: ['nn-scores-dates', scoresModel],
    enabled: tab === 'model_scores' && !!scoresModel && !isGbdtScoresModel,
    queryFn: () => api.nnDailyScoresDates<{ dates: string[] }>(scoresModel),
  })
  const scores = useQuery({
    queryKey: ['nn-scores', scoresModel, scoresDate, scoresQ, scoresPage],
    enabled: tab === 'model_scores' && !!scoresModel && !isGbdtScoresModel,
    queryFn: () => {
      const p = new URLSearchParams({
        model_id: scoresModel, limit: String(SCORES_PAGE), offset: String(scoresPage * SCORES_PAGE),
      })
      if (scoresDate) p.set('date', scoresDate)
      if (scoresQ) p.set('q', scoresQ)
      return api.nnDailyScores<{ status?: string; day?: string; total?: number
        /** 这份快照**实际**几点算出来的(HH:MM)。历史快照没这个字段 ⇒ 空串, 显示"—" */
        scored_at?: string
        items?: { symbol: string; name?: string; rank: number; raw_score: number | null
          ema_score: number; price: number; tradable: boolean; why?: string }[] }>(p)
    },
  })
  // 本页显示模型每日快照；全市场实时快照在独立页签。GBDT 候选复用决策流水。
  const gbdtDates = useQuery({
    queryKey: ['gbdt-scores-dates', scoresModel],
    enabled: tab === 'model_scores' && !!scoresModel && isGbdtScoresModel,
    queryFn: () => api.decisionDates<{ dates: string[] }>(scoresModel),
  })
  const gbdtLatestDate = (gbdtDates.data?.dates ?? []).slice(-1)[0] || ''
  const gbdtCandidates = useQuery({
    queryKey: ['gbdt-candidates', scoresModel, scoresDate || gbdtLatestDate],
    enabled: tab === 'model_scores' && !!scoresModel && isGbdtScoresModel && !!(scoresDate || gbdtLatestDate),
    queryFn: () => {
      const p = new URLSearchParams({ model_id: scoresModel, date: scoresDate || gbdtLatestDate, limit: '500' })
      return api.decisions<{ items: DecisionRec[]; total: number }>(p)
    },
  })
  const total = flow.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE))
  const rec = explain.data?.record
  const ex = explain.data?.explain
  const st = struct.data

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="决策透视" subtitle="模型每笔买/拒的完整依据(特征→打分→阈值) + 单笔解剖 + 模型结构" />
      <div className="flex-1 overflow-auto px-5 py-5">
        <div className="max-w-6xl mx-auto space-y-4">

          <div className="flex flex-wrap items-center gap-2">
            {(['flow', 'explain', 'structure', 'scores', 'model_scores'] as const).map(t => (
              <button key={t} onClick={() => setTab(t)}
                className={`h-8 px-4 shrink-0 whitespace-nowrap rounded-lg text-xs font-medium ${tab === t ? 'bg-accent text-white' : 'bg-surface ring-1 ring-border/40 text-secondary'}`}>
                {t === 'flow' ? '决策流水' : t === 'explain' ? '单笔解剖' : t === 'structure' ? '模型结构'
                  : t === 'scores' ? '全市场打分' : '模型打分'}
              </button>
            ))}
            {tab === 'flow' && (
              // sm 以下不用 ml-auto 顶到右边(那会在换行后留一大段空白), 直接跟在后面换行
              <div className="flex flex-wrap items-center gap-2 sm:ml-auto">
                <input type="date" value={filterDate}
                  onChange={e => { setFilterDate(e.target.value); setPage(0) }}
                  className="h-8 px-2 shrink-0 rounded-lg bg-surface ring-1 ring-border/40 text-xs" />

                <select value={filterModel} onChange={e => { setFilterModel(e.target.value); setPage(0) }}
                  className="h-8 px-2 shrink-0 rounded-lg bg-surface ring-1 ring-border/40 text-xs max-w-[13rem]">
                  <option value="">全部模型</option>
                  {(decModels.data?.items ?? []).map(m => (
                    <option key={m.model_id} value={m.model_id}>
                      {m.model_name || m.model_id}（{m.n}条 · 至{m.last_date}）
                    </option>
                  ))}
                </select>
                <select value={filterDec} onChange={e => { setFilterDec(e.target.value); setPage(0) }}
                  className="h-8 px-2 shrink-0 rounded-lg bg-surface ring-1 ring-border/40 text-xs">
                  <option value="">全部决策</option>
                  <option value="bought">只看买入</option>
                  <option value="rejected">只看拒绝</option>
                  <option value="stale">只看超时</option>
                </select>
                {(filterDate || filterModel || filterDec) && (
                  <button onClick={() => { setFilterDate(''); setFilterModel(''); setFilterDec(''); setPage(0) }}
                    className="h-8 px-2 shrink-0 whitespace-nowrap rounded-lg bg-surface ring-1 ring-border/40 text-xs text-secondary">
                    清除筛选
                  </button>
                )}
              </div>
            )}
          </div>

          {tab === 'flow' && (
            <div className="rounded-card border border-border bg-surface overflow-hidden">
              {flow.isLoading ? <div className="p-8 text-center text-secondary text-sm">加载中…</div>
              : flow.isError && flow.data === undefined ? <QueryFailure what="决策流水" error={flow.error} onRetry={() => void flow.refetch()} />
              : !flow.data?.items.length ? (
                <div className="p-10 text-center text-secondary text-sm">
                  暂无决策记录。盘中模型(GBDT/遗传)每笔终局买/拒会记录在此——含完整特征值与打分依据, 交易时段产生。
                </div>
              ) : (
                <table className="w-full text-xs">
                  <thead className="bg-base/50 text-secondary"><tr className="text-left">
                    <th className="px-3 py-2">时间</th><th className="px-3 py-2">模型</th>
                    <th className="px-3 py-2">标的</th><th className="px-3 py-2">信号</th>
                    <th className="px-3 py-2">决策</th><th className="px-3 py-2">原因/成交</th>
                    <th className="px-3 py-2">打分</th><th className="px-3 py-2"></th></tr></thead>
                  <tbody>{flow.data.items.map(r => (
                    <tr key={r.id} className="border-t border-border/40">
                      <td className="px-3 py-2 font-mono text-secondary whitespace-nowrap">{r.ts?.slice(5, 16).replace('T', ' ')}</td>
                      <td className="px-3 py-2">{r.model_name || r.model_id}
                        <span className="ml-1 text-[10px] text-secondary">{r.model_kind === 'gbdt' ? 'GBDT' : r.model_kind === 'bar_nn' ? '神经网络' : '遗传'}</span></td>

                      <td className="px-3 py-2 whitespace-nowrap">
                        {r.name
                          ? <><span>{r.name}</span>
                              <span className="ml-1 font-mono text-[10px] text-secondary">{r.code}</span></>
                          : <span className="font-mono">{r.code}</span>}
                      </td>
                      <td className="px-3 py-2 text-secondary max-w-[16rem] truncate" title={r.sig_title}>{r.sig_title}</td>
                      <td className="px-3 py-2">
                        <span className={`px-2 py-0.5 rounded ${DECISION_BADGE[r.decision] ?? ''}`}>{DECISION_TEXT[r.decision] ?? r.decision}</span>

                        {r.executed === false && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-warning/10 text-warning text-[10px]" title={r.not_filled_reason}>未成交</span>
                        )}
                        {r.executed === true && r.decision === 'hold' && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-red-500/10 text-red-500 text-[10px]">补齐成交</span>
                        )}

                        {r.decision === 'hold' && r.held_actual === false && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-warning/10 text-warning text-[10px]">目标持有·未持仓</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-secondary">{buyDetail(r)}</td>
                      <td className="px-3 py-2 font-mono">
                        {r.score !== undefined && r.score !== null
                          ? <span className={r.threshold != null && r.score > r.threshold ? 'text-red-500' : 'text-secondary'}>
                              {r.score.toFixed(3)}<span className="text-[10px] text-secondary">/{r.threshold?.toFixed(3)}</span></span>
                          : '—'}
                      </td>
                      <td className="px-3 py-2">
                        <button onClick={() => { setRecId(r.id); setTab('explain') }}
                          className="text-accent hover:underline">解剖</button>
                      </td>
                    </tr>))}</tbody>
                </table>
              )}
              {pages > 1 && (
                <div className="flex items-center justify-center gap-3 p-3 border-t border-border/40 text-xs">
                  <button disabled={page === 0} onClick={() => setPage(p => p - 1)} className="disabled:opacity-40">上一页</button>
                  <span className="text-secondary">{page + 1} / {pages}</span>
                  <button disabled={page >= pages - 1} onClick={() => setPage(p => p + 1)} className="disabled:opacity-40">下一页</button>
                </div>
              )}
            </div>
          )}


          {tab === 'flow' && (flowDaily.data?.days?.length ?? 0) > 0 && (() => {
            const metrics = Array.from(new Set(
              flowDaily.data!.models.flatMap(m => Object.keys(m.by_decision))))
            return (
            <div className="mt-3 rounded-card border border-border bg-surface p-4">

              <div className="flex flex-wrap items-center gap-2 mb-2">
                <span className="text-xs font-medium">按天决策趋势 · 分模型</span>
                <span className="text-[10px] text-secondary">近 {flowDaily.data?.days.length} 天(北京时间)</span>
                <div className="ml-auto flex flex-wrap justify-end gap-1">
                  {(['total', ...metrics]).map(k => (
                    <button key={k} onClick={() => setDailyMetric(k)}
                      className={`h-6 px-2 rounded text-[11px] ${dailyMetric === k
                        ? 'bg-accent text-white' : 'bg-base text-secondary ring-1 ring-border/40'}`}>
                      {k === 'total' ? '全部' : (DECISION_METRIC_LABEL[k] ?? k)}
                    </button>
                  ))}
                </div>
              </div>
              <Chart height={220} option={{
                grid: { left: 40, right: 16, top: 28, bottom: 28 },
                legend: { top: 0, textStyle: { fontSize: 10 }, type: 'scroll' },
                xAxis: { type: 'category', data: flowDaily.data!.days.map(d => d.slice(5)), axisLabel: { fontSize: 10 } },
                yAxis: { type: 'value', minInterval: 1, axisLabel: { fontSize: 10 } },
                tooltip: { trigger: 'axis' },
                series: flowDaily.data!.models.map(m => ({
                  name: `${m.name}${m.kind === 'gbdt' ? '(GBDT)' : m.kind === 'bar_nn' ? '(神经网络)' : ''}`,
                  type: 'bar', stack: 'x', barMaxWidth: 28,
                  data: dailyMetric === 'total' ? m.total : (m.by_decision[dailyMetric] ?? m.total.map(() => 0)),
                })),
              }} />
            </div>
            )
          })()}

          {tab === 'explain' && (
            !recId ? <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">从「决策流水」点某笔的「解剖」进入</div>
            : explain.isLoading ? <div className="p-8 text-center text-secondary text-sm">加载中…</div>
            : explain.isError && explain.data === undefined ? <QueryFailure what="决策解剖" error={explain.error} onRetry={() => void explain.refetch()} />
            : !rec ? <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">记录不存在</div>
            : (
              <div className="space-y-4">
                <div className="rounded-card border border-border bg-surface p-4 text-sm flex flex-wrap gap-x-8 gap-y-1">
                  <span>{rec.model_name} <span className="text-[10px] text-secondary">{rec.model_kind === 'gbdt' ? 'GBDT' : rec.model_kind === 'bar_nn' ? '神经网络组合' : '遗传'}</span></span>
                  <span>{rec.name || ''}<span className="ml-1 font-mono text-[11px] text-secondary">{rec.code}</span></span>
                  <span className={`px-2 rounded ${DECISION_BADGE[rec.decision] ?? ''}`}>{DECISION_TEXT[rec.decision] ?? rec.decision}</span>
                  {rec.reason && <span className="text-warning">{rec.reason}</span>}
                  <span className="text-secondary truncate max-w-[24rem]" title={rec.sig_title}>{rec.sig_title}</span>
                </div>
                {ex && (
                  <div className="rounded-card border border-border bg-surface p-4">
                    <div className="text-xs text-secondary mb-2">
                      逐树贡献(红=推向买, 绿=推向拒): 求和 {ex.raw_sum > 0 ? '+' : ''}{ex.raw_sum.toFixed(3)}
                      {' '}→ sigmoid → <b className={ex.score > ex.threshold ? 'text-red-500' : ''}>{ex.score.toFixed(4)}</b>
                      {' '}vs 阈值 {ex.threshold.toFixed(4)} → {ex.score > ex.threshold ? '买入' : '不买'}
                    </div>
                    <Chart height={220} option={{
                      grid: { left: 40, right: 16, top: 8, bottom: 24 },
                      xAxis: { type: 'category', data: ex.per_tree.map((_, i) => `树${i + 1}`), axisLabel: { fontSize: 10 } },
                      yAxis: { type: 'value', axisLabel: { fontSize: 10 } },
                      tooltip: { trigger: 'axis' },
                      series: [{ type: 'bar', data: ex.per_tree.map(v => ({ value: v, itemStyle: { color: v > 0 ? '#ef4444' : '#22c55e' } })) }],
                    }} />
                  </div>
                )}
                {rec.model_kind === 'bar_nn' && rec.features && (() => {
                  const f = rec.features as Record<string, number | boolean | null>
                  const rk = Number(f.rank ?? 0), tot = Number(f.rank_total ?? 0)
                  const inR = typeof f.in_rank === 'number' ? f.in_rank : null
                  const outR = typeof f.out_rank === 'number' ? f.out_rank : null
                  return (
                    <div className="rounded-card border border-border bg-surface p-4 text-xs space-y-2">
                      <div className="text-secondary">神经网络决策明细</div>
                      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                        <div className="rounded border border-border/60 p-2">
                          <div className="text-secondary text-[10px]">CNN原始分</div>
                          <div className="font-mono text-sm">{f.raw_score != null ? Number(f.raw_score).toFixed(4) : '—'}</div>
                        </div>
                        <div className="rounded border border-border/60 p-2">
                          <div className="text-secondary text-[10px]">EMA平滑分</div>
                          <div className="font-mono text-sm text-red-500">{f.ema_score != null ? Number(f.ema_score).toFixed(4) : '—'}</div>
                        </div>
                        <div className="rounded border border-border/60 p-2">
                          <div className="text-secondary text-[10px]">全市场排名</div>
                          <div className="font-mono text-sm">#{rk || '—'} / {tot || '—'}</div>
                        </div>
                        <div className="rounded border border-border/60 p-2">
                          <div className="text-secondary text-[10px]">可交易性</div>
                          <div className={`text-sm ${f.tradable === false ? 'text-warning' : 'text-foreground'}`}>
                            {f.tradable === false ? '不可买' : '可交易'}
                          </div>
                        </div>
                      </div>
                      {inR != null && outR != null && <div className="pt-1">
                        <div className="text-secondary mb-1">缓冲带位置(进前{inR} / 出前{outR})</div>
                        <div className="relative h-6 rounded bg-base border border-border/60 overflow-hidden">
                          <div className="absolute inset-y-0 left-0 bg-red-500/15" style={{ width: `${Math.min(100, inR / Math.max(tot, 1) * 100)}%` }} />
                          <div className="absolute inset-y-0 bg-amber-500/10"
                            style={{ left: `${Math.min(100, inR / Math.max(tot, 1) * 100)}%`, width: `${Math.max(0, (outR - inR) / Math.max(tot, 1) * 100)}%` }} />
                          {rk > 0 && (
                            <div className="absolute inset-y-0 w-0.5 bg-foreground" style={{ left: `${Math.min(99.5, rk / Math.max(tot, 1) * 100)}%` }} />
                          )}
                          <div className="absolute inset-0 flex items-center justify-between px-2 text-[10px] text-secondary">
                            <span>买入区(前{inR})</span><span>保留区(前{outR})</span><span>卖出区</span>
                          </div>
                        </div>
                      </div>}
                      <div className="text-secondary">
                        判定: {inR == null || outR == null ? (DECISION_TEXT[rec.decision] ?? rec.decision) : rec.decision === 'bought' ? `排名进入前${inR} → 买入建仓` :
                          rec.decision === 'sold' ? `排名跌出前${outR} → 卖出` : `仍在前${outR}内 → 继续持有`}
                        {f.price != null && ` · 执行价 ${Number(f.price).toFixed(2)}`}
                      </div>
                    </div>
                  )
                })()}
                {rec.model_kind !== 'gbdt' && rec.model_kind !== 'bar_nn' && rec.thresholds && (
                  <div className="rounded-card border border-border bg-surface p-4 text-xs">
                    <div className="text-secondary mb-2">模型判定阈值</div>
                    {Object.entries(rec.thresholds).map(([key, value]) => (
                      <div key={key}>{rec.feature_labels?.[key] ?? key} = {value}</div>
                    ))}
                  </div>
                )}
                {rec.features && rec.model_kind === 'gbdt' && (
                  <div className="rounded-card border border-border bg-surface p-4">
                    <div className="text-xs text-secondary mb-2">决策时刻的特征值</div>
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-x-6 gap-y-1 text-xs">
                      {Object.entries(rec.features).map(([k, v]) => (
                        <div key={k} className="flex justify-between border-b border-border/30 py-0.5">
                          <span className="text-secondary" title={k}>{rec.feature_labels?.[k] ?? k}</span>
                          <span className="font-mono">{typeof v === 'number' ? (Math.abs(v) >= 1000 ? v.toFixed(0) : v.toFixed(4)) : String(v ?? '—')}</span>
                        </div>))}
                    </div>
                  </div>
                )}
              </div>
            )
          )}

          {tab === 'structure' && (
            <div className="space-y-4">
              <div className="flex gap-2 items-center">
                <select value={structModel} onChange={e => { setStructModel(e.target.value); setTreeIdx(0) }}
                  className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs min-w-[16rem]">
                  <option value="">选择模型…</option>
                  <option value="bar_nn">神经网络组合</option>
                  {structureModelOptions(models.data?.models ?? []).map(o => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
              </div>
              {isNNModel && structModel !== 'bar_nn' && (
                <div className="text-[11px] text-secondary">神经元透视读的是服务器当前这一份数据, 不区分具体网络或资金档模型。</div>
              )}
              {!structModel ? <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">选择一个模型查看结构</div>
              : struct.isLoading ? <div className="p-8 text-center text-secondary text-sm">加载中…</div>
              : struct.isError && struct.data === undefined ? <QueryFailure what="模型结构" error={struct.error} onRetry={() => void struct.refetch()} />
              : !st ? null
              : st.kind === 'nn_research' && st.available === false ? (
                <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">
                  {st.note || '未配置模型研究报告，请先导入本地研究报告。'}
                </div>
              ) : st.kind === 'gbdt' ? (
                <div className="space-y-4">
                  <div className="rounded-card border border-border bg-surface p-4 text-xs flex flex-wrap gap-x-8 gap-y-1">
                    <span>{st.name}</span><span>树数 {st.n_trees}</span>
                    <span>特征 {st.features?.length}</span>
                    <span>买入阈值 {st.score_threshold?.toFixed(4)}</span>
                    <span className="text-secondary">训练 {st.trained_at?.slice(0, 10)}</span>
                  </div>
                  <div className="rounded-card border border-border bg-surface p-4">
                    <div className="flex items-center gap-2 mb-2 text-xs">
                      <span className="text-secondary">第</span>
                      <select value={treeIdx} onChange={e => setTreeIdx(Number(e.target.value))}
                        className="h-7 px-2 rounded bg-base ring-1 ring-border/40">
                        {(st.trees ?? []).map((_, i) => <option key={i} value={i}>{i + 1}</option>)}
                      </select>
                      <span className="text-secondary">棵树(节点=特征分裂条件, 叶=贡献分; 红叶推向买)</span>
                    </div>
                    {st.trees?.[treeIdx] && st.features && (
                      <Chart height={480} option={{
                        tooltip: { trigger: 'item' },
                        series: [{ type: 'tree', data: [treeToEcharts(st.trees[treeIdx], st.features, st.feature_labels)],
                          top: 8, bottom: 8, left: 40, right: 120, symbolSize: 8, orient: 'LR',
                          label: { fontSize: 10, position: 'top' },
                          leaves: { label: { position: 'right', fontSize: 10 } },
                          expandAndCollapse: true, initialTreeDepth: 4, roam: true }],
                      }} />
                    )}
                  </div>
                </div>
              ) : st.kind === 'nn_research_full' ? (
                <div className="space-y-4">
                  <div className="rounded-card border border-border bg-surface p-4 text-xs space-y-1">
                    <div className="font-medium text-sm">{st.name}
                      <span className="ml-2 text-[10px] text-secondary">更新 {st.updated_at}
                        {st.scores_kind === 'rolling' ? ' · 滚动重训分数' : ' · 单折分数'}</span></div>
                    <div className="text-secondary">数据: {st.overview?.data}</div>
                    <div className="text-secondary">模型: {st.overview?.model}</div>
                    <div className="text-secondary">形态: {st.overview?.form}</div>
                  </div>
                  {st.equity_curve && st.equity_curve.length > 1 && (
                    <div className="rounded-card border border-border bg-surface p-4">
                      <div className="text-xs text-secondary mb-2">
                        组合净值
                        {' '}· 年化: {Object.entries(st.final_ann_by_year ?? {}).map(([y, v]) => `${y} ${v > 0 ? '+' : ''}${v}%`).join(' / ')}
                      </div>
                      <Chart height={260} option={{
                        grid: { left: 48, right: 16, top: 10, bottom: 24 },
                        xAxis: { type: 'category', data: st.equity_curve.map(p => p.date), axisLabel: { fontSize: 10 } },
                        yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 10 } },
                        tooltip: { trigger: 'axis' },
                        series: [{ type: 'line', data: st.equity_curve.map(p => p.equity), showSymbol: false, lineStyle: { width: 2, color: '#ef4444' } }],
                      }} />
                    </div>
                  )}
                  {st.ic_compare && (
                    <div className="rounded-card border border-border bg-surface p-4 text-xs">
                      <div className="text-secondary mb-2">选股能力对比(样本外 RankIC)</div>
                      {st.ic_compare.map((r, i) => (
                        <div key={i} className="flex items-center border-b border-border/30 py-1.5">
                          <span className="w-64">{r.name}</span>
                          <span className="font-mono font-medium w-20">{r.ic.toFixed(4)}</span>
                          <span className="text-secondary">{r.note}</span>
                        </div>))}
                    </div>
                  )}
                  {st.form_evolution && (
                    <div className="rounded-card border border-border bg-surface p-4 text-xs">
                      <div className="text-secondary mb-2">形态演进(净年化)</div>
                      <table className="w-full">
                        <thead className="text-secondary"><tr className="text-left">
                          <th className="py-1">形态</th><th>2023</th><th>2024</th><th>2025</th><th>2026</th><th>说明</th></tr></thead>
                        <tbody>{st.form_evolution.map((r, i) => (
                          <tr key={i} className="border-t border-border/30">
                            <td className="py-1.5">{r.form}</td>
                            {[r.y2023, r.y2024, r.y2025, r.y2026].map((v, j) => (
                              <td key={j} className={`font-mono ${v > 0 ? 'text-red-500' : 'text-green-600'}`}>{v > 0 ? '+' : ''}{v}%</td>))}
                            <td className="text-secondary">{r.note}</td>
                          </tr>))}</tbody>
                      </table>
                    </div>
                  )}
                  {st.notes && (
                    <div className="rounded-card border border-border bg-surface p-4 text-[11px] text-secondary space-y-1">
                      {st.notes.map((n, i) => <div key={i}>· {n}</div>)}
                    </div>
                  )}
                  {neurons.data?.stocks?.length ? (() => {
                    const ns = neurons.data.stocks
                    const cur = ns[Math.min(neuronIdx, ns.length - 1)]
                    const n = cur.kline.length
                    const xIdx = cur.kline.map((_, i) => i - n + 1)
                    return (
                      <div className="rounded-card border border-border bg-surface p-4 space-y-3">
                        <div className="flex items-center gap-2 flex-wrap text-xs">
                          <span className="text-secondary">神经元透视:</span>
                          <select value={neuronDate} onChange={e => { setNeuronDate(e.target.value); setNeuronIdx(0) }}
                            className="h-7 px-2 rounded-lg bg-base ring-1 ring-border/40 text-[11px]">
                            <option value="">最新({neurons.data.as_of})</option>
                            {(neuronDates.data?.dates ?? []).map(d => <option key={d} value={d}>{d}</option>)}
                          </select>
                          {ns.map((s, i) => (
                            <button key={s.symbol} onClick={() => setNeuronIdx(i)}
                              className={`h-7 px-3 rounded-lg font-mono ${i === neuronIdx ? 'bg-accent text-white' : 'bg-base ring-1 ring-border/40 text-secondary'}`}>
                              {s.symbol.split('.')[1]} <span className={s.score > 0 ? 'text-red-400' : ''}>{s.score.toFixed(2)}</span>
                            </button>))}
                        </div>
                        {neurons.data?.graph && (
                          <div>
                            <div className="text-[11px] text-secondary mb-1">
                              网络全景 — 每个点是一个神经元, 点越亮越大=看这只股票时它被激活得越强; 连线=神经元间的连接(粗=连接强)。切换上方股票, 点亮的通路会变。
                            </div>
                            <Chart height={340} option={buildNetworkOption(neurons.data.graph, cur, netPhase)} />
                            <div className="flex justify-end -mt-1">
                              <button onClick={() => setReplayKey(k => k + 1)} className="text-[11px] text-accent hover:underline">▶ 重播信号传播</button>
                            </div>
                          </div>
                        )}
                        <div>
                          <div className="text-[11px] text-secondary mb-1">决策依据 — 网络在看K线的哪里(蓝线=样本内K线走势, 红柱越高=网络打分时越关注那个时刻)</div>
                          <Chart height={200} option={{
                            grid: { left: 44, right: 44, top: 8, bottom: 20 },
                            xAxis: { type: 'category', data: xIdx, axisLabel: { fontSize: 9 } },
                            yAxis: [{ type: 'value', scale: true, axisLabel: { fontSize: 9 } },
                                    { type: 'value', max: 1, axisLabel: { show: false }, splitLine: { show: false } }],
                            tooltip: { trigger: 'axis' },
                            series: [
                              { type: 'line', data: cur.kline, showSymbol: false, lineStyle: { width: 1.5, color: '#3b82f6' }, name: 'close(相对)' },
                              { type: 'bar', yAxisIndex: 1, data: cur.saliency, itemStyle: { color: 'rgba(239,68,68,0.35)' }, name: '关注度' },
                            ],
                          }} />
                          <div className="text-[11px] text-foreground mt-1">{saliencyDigest(cur.saliency)}</div>
                        </div>
                        <details className="rounded border border-border/40 p-2">
                          <summary className="text-[11px] text-secondary cursor-pointer">
                            神经元内部激活(进阶·点开看) — 怎么读: 横轴=时间(左旧右新, 与上方K线同向); 纵轴=一个个神经元; 颜色越亮=该神经元在那个时刻被"点亮"(发现了它负责识别的模式)。逐层从具体形态到抽象趋势。
                          </summary>
                        {Object.entries(cur.activations).map(([layer, a]) => {
                          if (!a) return null
                          const heat: [number, number, number][] = []
                          a.forEach((row, ch) => row.forEach((v, t) => heat.push([t, ch, v])))
                          const vals = heat.map(h => h[2])
                          return (
                            <div key={layer} className="mt-2">
                              <div className="text-[11px] text-secondary mb-1">{layer} · 神经元激活</div>
                              <Chart height={Math.max(90, a.length * 2.2 + 40)} option={{
                                grid: { left: 44, right: 44, top: 4, bottom: 18 },
                                xAxis: { type: 'category', axisLabel: { fontSize: 8 } },
                                yAxis: { type: 'category', axisLabel: { show: false } },
                                visualMap: { min: Math.min(...vals), max: Math.max(...vals), show: false,
                                  inRange: { color: ['#0f172a', '#3b82f6', '#f59e0b', '#ef4444'] } },
                                tooltip: {},
                                series: [{ type: 'heatmap', data: heat, progressive: 2000 }],
                              }} />
                            </div>
                          )
                        })}
                        </details>
                        <div>
                          <div className="text-[11px] text-secondary mb-1">决策动态 — 近{cur.score_series.dates.length}日打分演变(灰=每日原始分, 红=EMA平滑分)</div>
                          <Chart height={180} option={{
                            grid: { left: 44, right: 16, top: 8, bottom: 20 },
                            xAxis: { type: 'category', data: cur.score_series.dates, axisLabel: { fontSize: 9 } },
                            yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 9 } },
                            tooltip: { trigger: 'axis' },
                            series: [
                              { type: 'line', data: cur.score_series.raw, showSymbol: false, lineStyle: { width: 1, color: '#94a3b8' }, name: 'raw' },
                              { type: 'line', data: cur.score_series.ema, showSymbol: false, lineStyle: { width: 2, color: '#ef4444' }, name: 'EMA' },
                            ],
                          }} />
                        </div>
                      </div>
                    )
                  })() : null}
                </div>
              ) : st.kind === 'nn_research' ? (
                <div className="space-y-4">
                  <div className="rounded-card border border-border bg-surface p-4 text-xs">
                    <div className="font-medium text-sm mb-1">{st.name}</div>
                    <div className="text-secondary">总参数 {st.params_total?.toLocaleString()}。{st.note}</div>
                  </div>
                  <div className="rounded-card border border-border bg-surface p-4">
                    <div className="text-xs text-secondary mb-2">网络结构(逐层)</div>
                    {(st.layers ?? []).map((l, i) => (
                      <div key={i} className="flex text-xs border-b border-border/30 py-1.5">
                        <span className="w-72 font-mono">{l.name}</span>
                        <span className="text-secondary">{l.desc}</span>
                      </div>))}
                  </div>
                  {st.results?.test_ic && (
                    <div className="rounded-card border border-border bg-surface p-4 text-xs">
                      <div className="text-secondary mb-2">样本外实测(RankIC, 越高选股排序能力越强)</div>
                      <div className="flex gap-6 flex-wrap">
                        {Object.entries(st.results.test_ic).map(([y, v]) => (
                          <span key={y}>{y}: <b>{v.toFixed(4)}</b></span>))}
                        <span>均值 <b className="text-red-500">{st.results.test_ic_mean.toFixed(4)}</b></span>
                        <span className="text-secondary">(手工特征基线 {st.results.baseline_lgb_ic_mean.toFixed(4)})</span>
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div className="rounded-card border border-border bg-surface p-4 text-xs">
                  <div className="font-medium text-sm mb-2">{st.name} <span className="text-[10px] text-secondary">遗传参数模型</span></div>
                  <div className="grid grid-cols-2 md:grid-cols-3 gap-x-6 gap-y-1">
                    {Object.entries(st.params ?? {}).map(([k, v]) => (
                      <div key={k} className="flex justify-between border-b border-border/30 py-0.5">
                        <span className="text-secondary">{k}</span>
                        <span className="font-mono">{typeof v === 'object' ? JSON.stringify(v).slice(0, 24) : String(v)}</span>
                      </div>))}
                  </div>
                </div>
              )}
            </div>
          )}

          {tab === 'structure' && isNNModel && (dailyHist.data?.days?.length ?? 0) > 0 && (
            <div className="rounded-card border border-border bg-surface p-4 mt-4">
              <div className="text-xs font-medium mb-0.5">每日分析回放 {dailyHist.data?.start} ~ {dailyHist.data?.end}
                {dailyHist.data?.total_ret_pct != null && (
                  <span className={`ml-2 ${dailyHist.data.total_ret_pct >= 0 ? 'text-red-500' : 'text-emerald-600'}`}>
                    区间收益 {dailyHist.data.total_ret_pct > 0 ? '+' : ''}{dailyHist.data.total_ret_pct}%</span>)}
              </div>
              <div className="text-[10px] text-secondary mb-2">{dailyHist.data?.note}</div>
              {(dailyHist.data?.equity?.length ?? 0) > 1 && (
                <div className="mb-3">
                  <Chart height={180} option={{
                    grid: { left: 44, right: 12, top: 8, bottom: 20 },
                    xAxis: { type: 'category', data: (dailyHist.data?.equity ?? []).map(p => p.date), axisLabel: { fontSize: 9 } },
                    yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 9 } },
                    tooltip: { trigger: 'axis', formatter: (ps: unknown) => {
                      const p = (ps as { dataIndex: number }[])[0]
                      const e = (dailyHist.data?.equity ?? [])[p.dataIndex]
                      return e ? `${e.date}<br/>净值 ${e.nav}<br/>当日 ${e.day_ret_pct != null ? (e.day_ret_pct > 0 ? '+' : '') + e.day_ret_pct + '%' : '—'}` : ''
                    } },
                    series: [{ type: 'line', data: (dailyHist.data?.equity ?? []).map(p => p.nav),
                      showSymbol: false, lineStyle: { width: 2, color: '#ef4444' },
                      areaStyle: { opacity: 0.06 } }],
                  }} />
                </div>
              )}
              {[...(dailyHist.data?.days ?? [])].reverse().map(d => (
                <div key={d.date} className="border-b border-border/30 py-1.5 text-xs">
                  <button onClick={() => setDailyOpen(dailyOpen === d.date ? '' : d.date)}
                    className="w-full flex items-center gap-3 text-left">
                    <span className="font-mono w-24">{d.date}</span>
                    {d.skipped ? <span className="text-secondary">数据不足, 跳过</span> : (<>
                      <span className="text-secondary">打分 {d.scorable}</span>
                      <span>持 {d.targets?.length ?? 0} 只</span>
                      <span className="text-red-500">买 {d.day_buys?.length ?? 0}</span>
                      <span className="text-emerald-600">卖 {d.day_sells?.length ?? 0}</span>
                      {d.fwd5_avg_pct != null && (
                        <span className={d.fwd5_avg_pct >= 0 ? 'text-red-500' : 'text-emerald-600'}>
                          5日后均值 {d.fwd5_avg_pct > 0 ? '+' : ''}{d.fwd5_avg_pct}%</span>)}
                      <span className="ml-auto text-secondary">{dailyOpen === d.date ? '▲' : '▾'}</span>
                    </>)}
                  </button>
                  {dailyOpen === d.date && d.targets && (
                    <div className="grid grid-cols-2 md:grid-cols-3 gap-1 mt-2">
                      {d.targets.map(t => (
                        <div key={t.sym} className="flex justify-between border border-border/40 rounded px-2 py-1">
                          <span className="truncate">#{t.rank} {t.name || t.sym}</span>
                          <span className={t.fwd5_pct == null ? 'text-secondary'
                            : t.fwd5_pct >= 0 ? 'text-red-500' : 'text-emerald-600'}>
                            {t.fwd5_pct != null ? `${t.fwd5_pct > 0 ? '+' : ''}${t.fwd5_pct}%` : '—'}</span>
                        </div>))}
                    </div>
                  )}
                </div>))}
            </div>
          )}

          {/* 全市场打分按网络展示，不需要先选资金档。 */}
          {tab === 'scores' && (
            <div className="space-y-4">
              <LiveMarketScorePanel />
            </div>
          )}

          {tab === 'model_scores' && (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2 items-center">
                <select value={isGbdtScoresModel ? GBDT_PREFIX + scoresModel : scoresNet?.networkId ?? ''}
                  onChange={e => { setScoresModel(resolveSelection(e.target.value, netOptions, gbdtList)?.modelId ?? ''); setScoresDate(''); setScoresPage(0) }}
                  className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs min-w-[16rem] max-w-full">
                  <option value="">选择网络或模型…</option>
                  {netOptions.length > 0 && (
                    <optgroup label="神经网络(同权重只列一次)">
                      {netOptions.map(o => <option key={o.networkId} value={o.networkId}>{o.text}</option>)}
                    </optgroup>
                  )}
                  {gbdtList.length > 0 && (
                    <optgroup label="GBDT">
                      {gbdtList.map(m => (
                        <option key={m.id} value={GBDT_PREFIX + m.id}>{m.name}{m.status === 'archived' ? '(已归档)' : ''}</option>
                      ))}
                    </optgroup>
                  )}
                </select>
                {scoresNet?.needsModelPicker && (
                  <select value={scoresModel}
                    onChange={e => { setScoresModel(e.target.value); setScoresDate(''); setScoresPage(0) }}
                    className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs max-w-full"
                    title="按哪个模型的资金档看">
                    {scoresNet.models.map(m => (
                      <option key={m.id} value={m.id}>{capitalText(m.initial_capital)} · {m.name}{m.status === 'archived' ? '(已归档)' : ''}</option>
                    ))}
                  </select>
                )}
                <label className="flex items-center gap-1 text-xs text-secondary select-none">
                  <input type="checkbox" checked={showArchivedScores}
                    onChange={e => setShowArchivedScores(e.target.checked)} />
                  显示已归档
                </label>
                {scoresModel && (
                  <select value={scoresDate} onChange={e => { setScoresDate(e.target.value); setScoresPage(0) }}
                    className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs">
                    <option value="">最新一天</option>
                    {(isGbdtScoresModel ? (gbdtDates.data?.dates ?? []) : (scoresDates.data?.dates ?? []))
                      .slice().reverse().map(d => (<option key={d} value={d}>{d}</option>))}
                  </select>
                )}
                {scoresModel && !isGbdtScoresModel && (
                  <input value={scoresQ} onChange={e => { setScoresQ(e.target.value); setScoresPage(0) }}
                    placeholder="按代码筛选(如 600000)"
                    className="h-8 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs w-48" />
                )}
              </div>
              {scoresNet?.needsModelPicker && (
                <div className="text-[11px] text-secondary">
                  同一网络的打分相同, 资金档只影响一手预算等可买性提示。
                </div>
              )}
              {!scoresModel ? (
                <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">
                  选择一个模型查看它自己的打分(NN=每天全市场快照, GBDT=盘中新闻驱动候选打分)
                </div>
              ) : isGbdtScoresModel ? (
                gbdtCandidates.isLoading ? <div className="p-8 text-center text-secondary text-sm">加载中…</div>
                : gbdtCandidates.isError && gbdtCandidates.data === undefined ? <QueryFailure what="GBDT 候选打分" error={gbdtCandidates.error} onRetry={() => void gbdtCandidates.refetch()} />
                : !(gbdtCandidates.data?.items ?? []).length && !(scoresDate || gbdtLatestDate) ? (
                  <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">
                    该模型还没有决策记录(GBDT只在新闻驱动候选出现时打分, 不是每天都有)
                  </div>
                ) : (
                  <div className="rounded-card border border-border bg-surface overflow-hidden">
                    <div className="px-4 py-2 text-xs text-secondary border-b border-border/40">
                      {scoresDate || gbdtLatestDate} · 当天候选 {gbdtCandidates.data?.total ?? 0} 只
                    </div>
                    <div className="overflow-auto max-h-[560px]">
                      <table className="w-full text-xs">
                        <thead className="sticky top-0 bg-base border-b border-border/40 text-secondary">
                          <tr>
                            <th className="text-left px-3 py-2">标的</th>
                            <th className="text-left px-3 py-2">决策</th>
                            <th className="text-right px-3 py-2">打分</th>
                            <th className="text-left px-3 py-2">原因/成交</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(gbdtCandidates.data?.items ?? []).map(r => (
                            <tr key={r.id} className="border-b border-border/20 hover:bg-base/60">
                              <td className="px-3 py-1.5">
                                {r.name
                                  ? <><span>{r.name}</span><span className="ml-1.5 font-mono text-[11px] text-secondary">{r.code}</span></>
                                  : <span className="font-mono">{r.code}</span>}
                              </td>
                              <td className="px-3 py-1.5">
                                <span className={`px-2 py-0.5 rounded ${DECISION_BADGE[r.decision] ?? ''}`}>{DECISION_TEXT[r.decision] ?? r.decision}</span>
                              </td>
                              <td className="text-right px-3 py-1.5 font-mono">
                                {r.score != null
                                  ? <span className={r.threshold != null && r.score > r.threshold ? 'text-red-500' : 'text-secondary'}>
                                      {r.score.toFixed(3)}<span className="text-[10px] text-secondary">/{r.threshold?.toFixed(3)}</span></span>
                                  : '—'}
                              </td>
                              <td className="px-3 py-1.5 text-secondary">{buyDetail(r)}</td>
                            </tr>
                          ))}
                          {!(gbdtCandidates.data?.items ?? []).length && (
                            <tr><td colSpan={4} className="px-3 py-10 text-center text-secondary">这天没有候选记录</td></tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )
              ) : (() => {
                // 只有**这个资金档自己的**官方每日快照(含 ema_score, 那才是驱动它
                // 调仓的数据)。实时/网络级的东西在「全市场打分」tab, 见上面的说明。
                const src = scores.data
                return scores.isLoading ? (
                  <div className="p-8 text-center text-secondary text-sm">加载中…</div>
                ) : scores.isError && src === undefined ? (
                  <QueryFailure what="全市场打分" error={scores.error} onRetry={() => void scores.refetch()} />
                ) : src?.status === 'no_data' ? (
                  <div className="p-10 text-center text-secondary text-sm rounded-card border border-border bg-surface">
                    该模型还没有落盘的全市场打分(0.1.318起才开始记录, 等下一次打分job跑完)
                  </div>
                ) : (
                  <div className="rounded-card border border-border bg-surface overflow-hidden">
                    <div className="px-4 py-2 text-xs text-secondary border-b border-border/40 flex justify-between items-center">
                      <span className="flex items-center gap-2">
                        <span className="px-1.5 py-0.5 rounded bg-surface ring-1 ring-border/40">官方每日快照</span>
                        <span>{src?.day}
                          {src?.scored_at ? ` ${src.scored_at} 打分` : ''}
                          (全市场共 {src?.total ?? 0} 只可打分)</span>
                        <InfoPopover
                          label="原始分/EMA分说明"
                          title="原始分 与 EMA分 是什么"
                          width={340}
                        >
                          <p className="text-muted">
                            <span className="font-medium text-foreground">原始分</span>由模型接入方提供。
                            分数的量纲和含义取决于模型。
                          </p>
                          <p className="mt-1.5 text-muted">
                            <span className="font-medium text-foreground">EMA分</span>是对原始分做
                            指数平滑的结果，平滑周期和调仓规则由模型配置。
                          </p>
                          <div className="mt-2 border-t border-border/60 pt-2 text-muted">
                            本表显示模型的每日快照。「全市场打分」显示接入方提供的盘中快照。
                          </div>
                        </InfoPopover>
                      </span>
                      <span>第 {scoresPage + 1} / {Math.max(1, Math.ceil((src?.total ?? 0) / SCORES_PAGE))} 页</span>
                    </div>
                    <div className="overflow-auto max-h-[560px]">
                      <table className="w-full text-xs">
                        <thead className="sticky top-0 bg-base border-b border-border/40 text-secondary">
                          <tr>
                            <th className="text-right px-3 py-2">排名</th>
                            <th className="text-left px-3 py-2">股票</th>
                            <th className="text-right px-3 py-2">原始分</th>
                            <th className="text-right px-3 py-2">EMA分</th>
                            <th className="text-right px-3 py-2">现价</th>
                            <th className="text-left px-3 py-2"
                              title="模型今天能不能真的买进来: 涨停买不到、成交额太小(流动性不足)、以及每日快照里这档资金连一手都买不起, 都算不可买入。">
                              可否买入
                            </th>
                          </tr>
                        </thead>
                        <tbody>
                          {(src?.items ?? []).map(it => {
                            {/* 此处高亮表示当日原始分高于 EMA 平滑分。
                                每日快照本就带 raw/ema 两列, 前端直接比, 无后端依赖;
                                raw 缺失(老快照)不标 —— 不知道就不猜。 */}
                            const rising = it.raw_score != null && it.raw_score > it.ema_score
                            return (
                            <tr key={it.symbol}
                              title={rising ? '当日原始分高于 EMA 平滑分' : undefined}
                              className={`border-b border-border/20 hover:bg-base/60 ${rising ? 'bg-amber-400/10' : ''}`}>
                              <td className="text-right px-3 py-1.5 text-secondary">{it.rank}</td>
                              <td className="px-3 py-1.5">
                                {it.name || <span className="text-secondary">—</span>}
                                <span className="ml-1.5 font-mono text-[11px] text-secondary">{it.symbol}</span>
                              </td>
                              <td className="text-right px-3 py-1.5 font-mono">
                                {rising ? <span className="mr-1 text-amber-800 dark:text-amber-500" aria-label="刚启动">▲</span> : null}
                                {it.raw_score?.toFixed(4) ?? '—'}
                              </td>
                              <td className="text-right px-3 py-1.5 font-mono">{it.ema_score.toFixed(4)}</td>
                              <td className="text-right px-3 py-1.5 font-mono">{it.price.toFixed(2)}</td>
                              <td className="px-3 py-1.5">
                                {it.tradable
                                  ? <span className="text-red-500">可买入</span>
                                  : <span className="text-secondary">{it.why || '不可买入'}</span>}
                              </td>
                            </tr>
                            )
                          })}
                          {!(src?.items ?? []).length && (
                            <tr><td colSpan={6} className="px-3 py-10 text-center text-secondary">这一页没有匹配的股票</td></tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                    <div className="flex items-center justify-center gap-3 py-3 text-xs border-t border-border/40">
                      <button onClick={() => setScoresPage(p => Math.max(0, p - 1))} disabled={scoresPage <= 0}
                        className="px-3 py-1 border border-border/40 rounded disabled:opacity-40">上一页</button>
                      <button onClick={() => setScoresPage(p => p + 1)}
                        disabled={(scoresPage + 1) * SCORES_PAGE >= (src?.total ?? 0)}
                        className="px-3 py-1 border border-border/40 rounded disabled:opacity-40">下一页</button>
                    </div>
                  </div>
                )
              })()}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
