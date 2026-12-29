import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { Neural3DStack } from '@/components/Neural3DStack'
import { api } from '@/lib/api'
import { echarts, type EChartsInstance } from '@/lib/echartsSetup'

/** 全市场打分按网络归组，展示网络输出与激活快照。 */
interface TopRow {
  symbol: string; name?: string; rank: number
  raw_score: number; price: number; tradable: boolean; why?: string


  // model_scores tab)。全市场打分只看网络原始输出, 不叠加组合层的择时标记。
  ema_score?: number | null; rising?: boolean | null
}
interface ScoreFrame {
  time: string; scorable: number; tradable: number | null
  p10: number; p25: number; median: number; p75: number; p90: number; mean: number
  top: TopRow[]
  rising_count?: number | null
}
interface NeuronFrame {
  time: string; n_stocks: number; mean_score?: number
  node_act?: Record<string, number[]>; saliency?: number[]
}
interface Graph { layers: [string, number][]; edges: [number, number, number, number, number][] }
interface NnNetwork {
  network_id: string; model_ids: string[]; model_names: string[]

  // 登记表里编辑, trained_at/params_total 是登记时从关联模型 lineage 抄的快照。
  label?: string; note?: string; trained_at?: string; params_total?: number | null
}

// 编辑过的 label, 否则取组内最短的模型名(通常后缀修饰最少、信息密度最高)兜底。
// ⚠️ 只在 i 按钮详情里展示("名称: ..."一行), tab 本身只显示纯编号——加了i按钮
// 详情面板里空间够, 不再像早前tab上那样截断到12字符。
function networkDisplayName(n: NnNetwork): string {
  return n.label || (n.model_names.length
    ? n.model_names.reduce((a, b) => (b.length < a.length ? b : a)) : '')
}

const hhmm = (t: string) => `${t.slice(0, 2)}:${t.slice(2)}`

// 页面每分钟检查新快照。
const REFRESH_MS = 60_000

// 才是稳定的——memo 在这基础上才能真正拦下"父组件重渲染但 option/height 都没变"
// 这种情形, 之前 option 每次都是新对象, memo 加了也是摆设。
const Chart = memo(function Chart({ option, height }: { option: EChartsOption; height: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const inst = useRef<EChartsInstance | null>(null)
  useEffect(() => {
    if (!ref.current) return
    inst.current = echarts.init(ref.current)
    const onR = () => inst.current?.resize()
    window.addEventListener('resize', onR)
    return () => { window.removeEventListener('resize', onR); inst.current?.dispose(); inst.current = null }
  }, [])
  useEffect(() => { inst.current?.setOption(option, true) }, [option])
  return <div ref={ref} style={{ height }} className="w-full" />
})

/** 分位数带: 配色改站点 accent/secondary(与全站图表同一套惯例, 见 DecisionLens 里
 * 其它 echarts 图), 不再是与全站无关的青色荧光。 */
function bandOption(frames: ScoreFrame[], curIdx: number): EChartsOption {
  const band = (lo: keyof ScoreFrame, hi: keyof ScoreFrame, color: string, key: string) => ([
    { type: 'line' as const, name: key, stack: key, symbol: 'none', lineStyle: { opacity: 0 },
      data: frames.map(f => f[lo] as number), silent: true },
    { type: 'line' as const, name: `${key}_`, stack: key, symbol: 'none', lineStyle: { opacity: 0 },
      areaStyle: { color, opacity: 1 },
      data: frames.map(f => (f[hi] as number) - (f[lo] as number)), silent: true },
  ])
  return {
    backgroundColor: 'transparent',
    grid: { left: 54, right: 14, top: 12, bottom: 24 },
    tooltip: {
      trigger: 'axis',
      formatter: (ps: unknown) => {
        const f = frames[(ps as { dataIndex: number }[])?.[0]?.dataIndex ?? 0]
        if (!f) return ''
        return `${hhmm(f.time)}<br/>可打分 ${f.scorable}`
          + `${f.tradable != null ? ` · 可买入 ${f.tradable}` : ''}`
          + `<br/>p90 ${f.p90}<br/>p75 ${f.p75}<br/><b>中位 ${f.median}</b><br/>p25 ${f.p25}<br/>p10 ${f.p10}`
      },
    },
    xAxis: { type: 'category', data: frames.map(f => hhmm(f.time)),
             axisLabel: { fontSize: 9, color: '#94a3b8' },
             axisLine: { lineStyle: { color: '#94a3b855' } } },
    yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 9, color: '#94a3b8' },
             splitLine: { lineStyle: { color: '#94a3b822' } } },
    series: [
      ...band('p10', 'p90', 'rgba(239,68,68,0.08)', 'a'),
      ...band('p25', 'p75', 'rgba(239,68,68,0.18)', 'b'),
      { type: 'line', symbol: 'none', data: frames.map(f => f.median),
        lineStyle: { width: 2, color: '#ef4444' },
        markLine: { silent: true, symbol: 'none', label: { show: false },
                    lineStyle: { color: '#94a3b8', width: 1.5, type: 'dashed' },
                    data: [{ xAxis: curIdx }] } },
    ],
    legend: { show: false },
  }
}

function saliencyOption(sal: number[]): EChartsOption {
  const n = sal.length
  return {
    backgroundColor: 'transparent',
    grid: { left: 54, right: 14, top: 10, bottom: 22 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: sal.map((_, i) => `${Math.round((i - n + 1) * (240 / n) / 48)}d`),
             axisLabel: { fontSize: 9, color: '#94a3b8', interval: Math.max(0, Math.floor(n / 6)) },
             axisLine: { lineStyle: { color: '#94a3b855' } } },
    yAxis: { type: 'value', axisLabel: { fontSize: 9, color: '#94a3b8' },
             splitLine: { lineStyle: { color: '#94a3b822' } } },
    series: [{ type: 'bar', data: sal, itemStyle: { color: 'rgba(239,68,68,0.5)' } }],
  }
}

/** 选中个股的当日走势: 名次(左轴, 反向——名次越小越靠上)+ 原始分(右轴)。 */
function pickedOption(symbol: string,
                      series: { time: string; rank: number | null; score: number | null }[]): EChartsOption {
  const times = series.map(s => `${s.time.slice(0, 2)}:${s.time.slice(2)}`)
  return {
    backgroundColor: 'transparent',
    grid: { left: 44, right: 44, top: 26, bottom: 24 },
    tooltip: { trigger: 'axis' },
    legend: { data: ['名次', '原始分'], top: 0, textStyle: { fontSize: 10, color: '#94a3b8' } },
    xAxis: { type: 'category', data: times,
             axisLabel: { fontSize: 9, color: '#94a3b8' },
             axisLine: { lineStyle: { color: '#94a3b855' } } },
    yAxis: [
      // 名次反向: 第1名画在最上面, 符合"越高越好"的直觉
      { type: 'value', inverse: true, name: '名次', nameTextStyle: { fontSize: 9, color: '#94a3b8' },
        axisLabel: { fontSize: 9, color: '#94a3b8' },
        splitLine: { lineStyle: { color: '#94a3b822' } } },
      { type: 'value', name: '分', nameTextStyle: { fontSize: 9, color: '#94a3b8' },
        axisLabel: { fontSize: 9, color: '#94a3b8' }, splitLine: { show: false } },
    ],
    series: [
      // connectNulls:false —— 掉出榜单的截面如实断开, 不连成一条假的连续线
      { name: '名次', type: 'line', data: series.map(s => s.rank), yAxisIndex: 0,
        connectNulls: false, symbolSize: 4, itemStyle: { color: '#ef4444' },
        lineStyle: { color: '#ef4444' } },
      { name: '原始分', type: 'line', data: series.map(s => s.score), yAxisIndex: 1,
        connectNulls: false, symbolSize: 3, itemStyle: { color: '#94a3b8' },
        lineStyle: { color: '#94a3b8', type: 'dashed' } },
    ],
    title: { text: symbol, left: 'center', top: 0,
             textStyle: { fontSize: 10, color: '#94a3b8', fontWeight: 'normal' } },
  }
}


function dailyHistOption(symbol: string,
                         rows: { date: string; raw_score: number | null; price: number | null;
                                 rank: number | null }[]): EChartsOption {
  return {
    backgroundColor: 'transparent',
    grid: { left: 48, right: 52, top: 26, bottom: 26 },
    tooltip: {
      trigger: 'axis',
      formatter: (ps: unknown) => {
        const i = (ps as { dataIndex: number }[])?.[0]?.dataIndex ?? 0
        const r = rows[i]
        if (!r) return ''
        return `${r.date}<br/>分数 ${r.raw_score ?? '—'}`
          + `<br/>名次 ${r.rank ?? '—'}<br/>价格 ${r.price ?? '—'}`
      },
    },
    legend: { data: ['每日分数', '价格'], top: 0, textStyle: { fontSize: 10, color: '#94a3b8' } },
    xAxis: { type: 'category', data: rows.map(r => r.date.slice(5)),
             axisLabel: { fontSize: 9, color: '#94a3b8',
                          interval: Math.max(0, Math.floor(rows.length / 8)) },
             axisLine: { lineStyle: { color: '#94a3b855' } } },
    yAxis: [
      { type: 'value', scale: true, name: '分', nameTextStyle: { fontSize: 9, color: '#94a3b8' },
        axisLabel: { fontSize: 9, color: '#94a3b8' },
        splitLine: { lineStyle: { color: '#94a3b822' } } },
      { type: 'value', scale: true, name: '价', nameTextStyle: { fontSize: 9, color: '#94a3b8' },
        axisLabel: { fontSize: 9, color: '#94a3b8' }, splitLine: { show: false } },
    ],
    series: [
      { name: '每日分数', type: 'line', yAxisIndex: 0, connectNulls: false,
        data: rows.map(r => r.raw_score), symbolSize: 3,
        itemStyle: { color: '#ef4444' }, lineStyle: { color: '#ef4444', width: 2 } },
      { name: '价格', type: 'line', yAxisIndex: 1, connectNulls: false,
        data: rows.map(r => r.price), symbolSize: 0,
        itemStyle: { color: '#94a3b8' },
        lineStyle: { color: '#94a3b8', width: 1.5, type: 'dashed' } },
    ],
    title: { text: `${symbol} 逐日分数 vs 价格`, left: 'center', top: 0,
             textStyle: { fontSize: 10, color: '#94a3b8', fontWeight: 'normal' } },
  }
}


function Stat({ label, value, delta, fmt }: {
  label: string; value: number | null | undefined; delta?: number | null; fmt?: (v: number) => string
}) {
  const has = value != null && Number.isFinite(value)
  return (
    <div className="rounded-lg bg-base/60 ring-1 ring-border/40 px-3 py-2">
      <div className="text-secondary text-[10px]">{label}</div>
      <div className="font-mono text-sm flex items-baseline gap-1">
        {has ? (fmt ? fmt(value as number) : String(value)) : '—'}
        {delta != null && Math.abs(delta) > 1e-9 && (
          <span className={`text-[10px] ${delta > 0 ? 'text-red-500' : 'text-emerald-600'}`}>
            {delta > 0 ? '▲' : '▼'}{fmt ? fmt(Math.abs(delta)) : Math.abs(delta)}
          </span>
        )}
      </div>
    </div>
  )
}

export function LiveMarketScorePanel() {
  const [idx, setIdx] = useState<number | null>(null)     // null = 跟随最新
  const [playing, setPlaying] = useState(false)
  const [picked, setPicked] = useState<string | null>(null)  // 榜单里点开看走势的那只票

  const networks = useQuery({
    queryKey: ['nn-networks'], refetchInterval: 60_000,
    queryFn: () => api.nnNetworks<{ networks: NnNetwork[] }>(),
  })
  const [netIdx, setNetIdx] = useState(0)

  // ——点开显示训练时间/参数规模/关联模型/说明, 不止是tab上那行截断的简短标注)。
  const [showNetInfo, setShowNetInfo] = useState(false)
  const nets = networks.data?.networks ?? []
  const curNet = nets[Math.min(netIdx, Math.max(0, nets.length - 1))]
  const networkId = curNet?.network_id


  // 保留期有限(后端 LIVE_KEEP_DAYS), 一并回给前端如实提示, 不让人以为能一直往前翻。
  const days = useQuery({
    queryKey: ['nn-live-days', networkId], enabled: !!networkId,
    queryFn: () => api.nnLiveScoresDays<{ days: string[]; keep_days: number }>(networkId!),
  })
  // 选中的日期(空=跟随最新)。选了历史日期就**关掉自动刷新** —— 历史数据不会再变,

  const [pickDay, setPickDay] = useState('')
  const todayStr = new Date().toLocaleDateString('sv-SE')
  const dayList = days.data?.days ?? []
  const hasToday = dayList.includes(todayStr)

  // "全市场打分怎么没开盘的时候不能看之前的")。
  // 之前的行为是: 今天没数据 → 整个面板早退成一句"今日还没有实时打分快照" —— 而日期
  // 选择器就渲染在那句 return **之后**, 于是用户**够不到它**, 明明保留了 60 个交易日
  // 的历史却一天都看不了。
  // ⚠️ 回落必须**带来源标记**(本仓: 静默回退就是撒谎): 下面 banner 明说"今日尚无快照,
  // 正在看 X 的历史", 且自动刷新一并关掉 —— 不能让人以为这是今天的实时数据。
  const fallbackDay = (!pickDay && !hasToday && dayList.length) ? dayList[dayList.length - 1] : ''
  const effDay = pickDay || fallbackDay          // '' = 今天(有数据时)
  const isToday = !effDay || effDay === todayStr
  const [autoRefresh, setAutoRefresh] = useState(true)
  const liveOn = isToday && autoRefresh

  const scores = useQuery({
    queryKey: ['nn-live-timeline', networkId, effDay], enabled: !!networkId,
    refetchInterval: liveOn ? REFRESH_MS : false,
    queryFn: () => api.nnLiveScoresTimeline<{ status: string; day?: string; frames?: ScoreFrame[] }>(
      networkId!, 100, effDay || undefined),
  })
  const neurons = useQuery({
    queryKey: ['nn-live-neuron-timeline', networkId, effDay], enabled: !!networkId,
    refetchInterval: liveOn ? REFRESH_MS : false,
    queryFn: () => api.nnLiveNeuronsTimeline<{ status: string; frames?: NeuronFrame[]; graph?: Graph }>(
      networkId!, effDay || undefined),
  })

  const sFrames = useMemo(() => scores.data?.frames ?? [], [scores.data])
  const nByTime = useMemo(() => {
    const m = new Map<string, NeuronFrame>()
    for (const f of neurons.data?.frames ?? []) m.set(f.time, f)
    return m
  }, [neurons.data])

  const curIdx = idx == null ? Math.max(0, sFrames.length - 1) : Math.min(idx, sFrames.length - 1)
  const cur = sFrames[curIdx]
  const prev = curIdx > 0 ? sFrames[curIdx - 1] : undefined
  const nf = cur ? nByTime.get(cur.time) : undefined

  // 选中个股的当日走势: 从已有 frames 里把这只票每个截面的名次/分抽出来
  // (榜单只含前N名, 掉出榜的截面自然缺——如实断点, 不插值假装它一直在榜上)
  const pickedSeries = useMemo(() => {
    if (!picked) return []
    return sFrames.map(f => {
      const hit = f.top.find(r => r.symbol === picked)
      return { time: f.time, rank: hit?.rank ?? null, score: hit?.raw_score ?? null }
    })
  }, [picked, sFrames])


  // 调用会导致**每次渲染**都生成新对象引用, Chart 的 useEffect 依赖 option 引用,
  // 引用一变就重新 setOption——配合 pulse 挪走之前的每帧重渲染, 这几个 option 曾经
  // 跟着一起被迫每秒 setOption 60 次。缓存后只在真正依赖的数据变化时才重建。
  const bandOpt = useMemo(() => bandOption(sFrames, curIdx), [sFrames, curIdx])
  const saliencyOpt = useMemo(
    () => (nf?.saliency?.length ? saliencyOption(nf.saliency) : null), [nf])

  // 只在选中时才发请求; 历史不会变, 不轮询。
  const dailyHist = useQuery({
    queryKey: ['nn-symbol-daily', networkId, picked],
    enabled: !!networkId && !!picked,
    queryFn: () => api.nnSymbolDailyHistory<{ symbol: string; days: {
      date: string; rank: number | null; raw_score: number | null
      ema_score: number | null; price: number | null; tradable: boolean | null }[] }>(
      networkId!, picked!, 60),
  })
  const dailyOpt = useMemo(() => {
    const rows = dailyHist.data?.days ?? []
    return picked && rows.length > 1 ? dailyHistOption(picked, rows) : null
  }, [picked, dailyHist.data])

  const pickedOpt = useMemo(
    () => (picked && pickedSeries.length > 0 ? pickedOption(picked, pickedSeries) : null),
    [picked, pickedSeries])

  useEffect(() => {
    if (!playing || sFrames.length === 0) return
    const t = setInterval(() => {
      setIdx(i => {
        const next = (i == null ? sFrames.length - 1 : i) + 1
        if (next >= sFrames.length) { setPlaying(false); return sFrames.length - 1 }
        return next
      })
    }, 900)
    return () => clearInterval(t)
  }, [playing, sFrames.length])

  if (networks.isLoading || scores.isLoading) {
    return <div className="p-6 text-center text-secondary text-sm">加载全市场打分时间轴…</div>
  }
  if (!networkId) {
    return (
      <div className="p-8 text-center text-secondary text-sm rounded-card border border-border bg-surface">
        暂无在跑的NN网络
      </div>
    )
  }
  if (!sFrames.length) {
    // 走到这里 = **连一天历史都没有**(有历史的话上面 fallbackDay 已经回落过去了)。
    // 原本这句话在"今天还没出快照"时就会挡住整个面板, 而日期选择器渲染在它后面 ⇒

    return (
      <div className="p-8 text-center text-secondary text-sm rounded-card border border-border bg-surface">
        {dayList.length
          ? `所选日期(${effDay})没有快照`
          : '接入方尚未提供实时打分快照'}
        {dayList.length > 0 && (
          <div className="mt-3">
            <select value={pickDay} onChange={e => { setPickDay(e.target.value); setIdx(null) }}
              className="h-7 px-2 rounded-lg bg-base ring-1 ring-border/40 text-[11px]">
              <option value="">今天</option>
              {dayList.slice().reverse().map(d => <option key={d} value={d}>{d}</option>)}
            </select>
          </div>
        )}
      </div>
    )
  }
  const prevRank = new Map((prev?.top ?? []).map(r => [r.symbol, r.rank]))

  return (
    <div className="rounded-card border border-border bg-surface overflow-hidden">
      <div className="px-4 py-3 border-b border-border/60">
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-accent/10 text-accent">
            <span className="inline-block w-1.5 h-1.5 rounded-full bg-accent mr-1.5 animate-pulse" />
            全市场打分 · 神经网络实时状态
          </span>
          <span className="text-[11px] text-secondary">
            {scores.data?.day} · 当日 {sFrames.length} 个截面
            {nf ? ` · 样本 ${nf.n_stocks} 只(模型目标组合并集)` : ''}
          </span>
          <div className="ml-auto flex items-center gap-1.5">


            <select value={pickDay} onChange={e => { setPickDay(e.target.value); setIdx(null); setPlaying(false) }}
              className="h-7 px-2 rounded-lg bg-base ring-1 ring-border/40 text-[11px]">
              <option value="">{hasToday ? '今天' : `今天(无数据, 看 ${effDay})`}</option>
              {dayList.slice().reverse().map(d => (
                <option key={d} value={d}>{d}</option>
              ))}
            </select>
            {isToday && (
              <button onClick={() => setAutoRefresh(v => !v)}
                title={`页面每${REFRESH_MS / 1000}秒检查新快照`}
                className={`h-7 px-3 rounded-lg text-[11px] font-medium flex items-center gap-1.5 ${
                  autoRefresh ? 'bg-accent text-white' : 'bg-base ring-1 ring-border/40 text-secondary'}`}>
                <span className={autoRefresh ? 'animate-pulse' : ''}>●</span>
                {autoRefresh ? '自动刷新中' : '自动刷新已停'}
              </button>
            )}
            <button onClick={() => { setIdx(0); setPlaying(true) }}
              className="h-7 px-3 rounded-lg text-[11px] font-medium bg-accent text-white">▶ 回放当日</button>
            {playing && (
              <button onClick={() => setPlaying(false)}
                className="h-7 px-3 rounded-lg text-[11px] text-secondary bg-base ring-1 ring-border/40">暂停</button>
            )}
            <button onClick={() => { setIdx(null); setPlaying(false) }}
              className="h-7 px-3 rounded-lg text-[11px] text-secondary bg-base ring-1 ring-border/40">回到最新</button>
          </div>
        </div>

        {(nets.length > 1 || curNet) && (
          <div className="flex items-center gap-1 mb-2 overflow-x-auto sm:flex-wrap sm:overflow-visible -mx-1 px-1">
            {nets.length > 1 && nets.map((n, i) => (
              <button key={n.network_id} onClick={() => setNetIdx(i)}
                title={n.model_names.join('、')}
                className={`h-6 px-2 rounded text-[10px] shrink-0 ${i === netIdx
                  ? 'bg-accent text-white' : 'bg-base ring-1 ring-border/40 text-secondary'}`}>
                网络{i + 1}
              </button>
            ))}
            {curNet && (
              <button onClick={() => setShowNetInfo(v => !v)}
                title="名称/训练时间/参数规模/关联模型/说明"
                className={`h-6 w-6 shrink-0 rounded-full text-[11px] font-semibold flex items-center justify-center ${
                  showNetInfo ? 'bg-accent text-white' : 'bg-base ring-1 ring-border/40 text-secondary'}`}>
                i
              </button>
            )}
          </div>
        )}

        {showNetInfo && curNet && (
          <div className="mb-2 px-3 py-2 rounded-lg bg-base ring-1 ring-border/40 text-[11px] space-y-1">
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-secondary">
              <span>名称: {networkDisplayName(curNet) || '(无)'}</span>
              <span>训练时间: {curNet.trained_at || '未知'}</span>
              <span>参数规模: {curNet.params_total != null ? curNet.params_total.toLocaleString() : '未知'}</span>
              <span>network_id: <span className="font-mono">{curNet.network_id}</span></span>
            </div>
            {curNet.note && <div className="text-secondary">说明: {curNet.note}</div>}
            <div className="text-secondary">
              关联模型({curNet.model_names.length}): {curNet.model_names.join('、') || '无(权重已登记但当前没有模型引用)'}
            </div>
          </div>
        )}
        {/* 保留期如实提示 + 看历史时明说"已停自动刷新"(不假装还在实时) */}
        <div className="text-[10px] text-secondary mb-1.5">
          {isToday
            ? '接入方提供全市场打分快照'
            /* 自动回落与用户主动选历史要**说得不一样** —— 前者用户没点过任何东西,
               不写清楚就等于把昨天的数据当今天给他看(静默回退=撒谎)。 */
            : fallbackDay
              ? `今日尚无快照(盘前/非交易日) · 自动显示最近一个交易日 ${effDay} 的历史 —— 已停自动刷新`
              : `正在看历史(${effDay}) · 已停自动刷新 —— 历史快照不会再变`}
          {days.data?.keep_days ? ` · 实时快照只保留最近 ${days.data.keep_days} 个交易日` : ''}
        </div>
        <div className="flex items-center gap-3">
          <span className="text-[10px] text-secondary w-10">{hhmm(sFrames[0].time)}</span>
          <input type="range" min={0} max={sFrames.length - 1} value={curIdx}
            onChange={e => { setIdx(Number(e.target.value)); setPlaying(false) }}
            className="flex-1 accent-accent" />
          <span className="font-mono text-sm w-16 text-right text-accent">
            {cur ? hhmm(cur.time) : '—'}
          </span>
        </div>
      </div>

      {cur && (
        <div className="mt-2 border-t border-border/60">
          <div className="px-4 py-2 text-[11px] text-secondary flex items-center gap-2 flex-wrap">
            <span>{hhmm(cur.time)} 全市场前 {cur.top.length} 名 · 点行看它当日走势与逐日分数/价格</span>
            {picked && (
              <button onClick={() => setPicked(null)}
                className="ml-auto text-accent hover:underline">收起「{picked}」走势</button>
            )}
          </div>

          {pickedOpt && (
            <div className="px-4 pb-2">
              <Chart height={150} option={pickedOpt} />
            </div>
          )}

          {picked && (
            <div className="px-4 pb-3">
              {dailyOpt ? <Chart height={170} option={dailyOpt} /> : (
                <div className="h-[60px] flex items-center justify-center text-[11px] text-secondary">
                  {dailyHist.isLoading ? '加载逐日历史…'
                    : (dailyHist.data?.days?.length ?? 0) === 1
                      ? '只有 1 个交易日的记录, 画不出走势'
                      : '这只票还没有每日打分记录'}
                </div>
              )}
            </div>
          )}
          <div className="overflow-auto max-h-[420px]">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-base border-b border-border/40 text-secondary">
                <tr>
                  <th className="text-right px-3 py-2 w-14">排名</th>
                  <th className="text-center px-2 py-2 w-16">名次变化</th>
                  <th className="text-left px-3 py-2">股票</th>
                  <th className="text-right px-3 py-2">原始分</th>
                  <th className="text-right px-3 py-2">现价</th>
                  <th className="text-left px-3 py-2">可否买入</th>
                </tr>
              </thead>
              <tbody>
                {cur.top.map(r => {
                  const pr = prevRank.get(r.symbol)
                  const delta = pr == null ? null : pr - r.rank
                  return (
                    <tr key={r.symbol}
                      onClick={() => setPicked(picked === r.symbol ? null : r.symbol)}
                      className={`border-b border-border/20 cursor-pointer hover:bg-base/60 ${
                        picked === r.symbol ? 'bg-accent/10' : ''}`}>
                      <td className="text-right px-3 py-1.5 text-secondary">{r.rank}</td>

                      <td className="text-center px-2 py-1.5">
                        {pr == null ? <span className="text-accent">新</span>
                          : delta === 0 ? <span className="text-muted">—</span>
                          : <span className={delta! > 0 ? 'text-red-500' : 'text-emerald-600'}>
                              {delta! > 0 ? `▲${delta}` : `▼${-delta!}`}</span>}
                      </td>
                      <td className="px-3 py-1.5">
                        {r.name || <span className="text-secondary">—</span>}
                        <span className="ml-1.5 font-mono text-[11px] text-secondary">{r.symbol}</span>
                      </td>
                      <td className="text-right px-3 py-1.5 font-mono">{r.raw_score.toFixed(4)}</td>
                      <td className="text-right px-3 py-1.5 font-mono">{r.price.toFixed(2)}</td>
                      <td className="px-3 py-1.5">
                        {r.tradable
                          ? <span className="text-red-500">可买入</span>
                          : <span className="text-secondary">{r.why || '不可买入'}</span>}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 px-4 pt-3">
        <div className="lg:col-span-2">
          <div className="text-[11px] mb-1 text-secondary">
            网络此刻的状态(立体视图, 可拖拽旋转) — 每个格子是一个神经元, 越亮 = 该时刻
            在模型目标组合上的平均激活越强(不挑个股, 按只数算术平均)
          </div>
          {neurons.data?.graph
            ? <Neural3DStack graph={neurons.data.graph} frame={nf} />
            : <div className="h-[260px] flex items-center justify-center text-[11px] text-secondary">
                该时刻还没有神经元激活数据(需模型有目标持仓)
              </div>}
        </div>
        <div className="grid grid-cols-2 gap-2 content-start">
          <Stat label="可打分只数" value={cur?.scorable} />
          <Stat label="其中可买入" value={cur?.tradable} />
          <Stat label="全市场中位分" value={cur?.median}
            delta={prev ? (cur!.median - prev.median) : null} fmt={v => v.toFixed(4)} />
          <Stat label="前10%分位" value={cur?.p90}
            delta={prev ? (cur!.p90 - prev.p90) : null} fmt={v => v.toFixed(4)} />
          <div className="col-span-2">
            <Stat label="目标组合平均打分(网络输出)" value={nf?.mean_score}
              delta={(() => {
                const p = prev ? nByTime.get(prev.time)?.mean_score : undefined
                return (nf?.mean_score != null && p != null) ? nf.mean_score - p : null
              })()} fmt={v => v.toFixed(4)} />
          </div>
        </div>
      </div>

      <div className="px-4 pt-3">
        <div className="text-[11px] mb-1 text-secondary">
          全市场分数分布怎么演化 — 深带=中间50%(p25~p75), 浅带=p10~p90, 红线=中位数,
          虚线=当前时刻。整条带上移 = 网络对全市场的评分在普遍抬升
        </div>
        <Chart height={190} option={bandOpt} />
      </div>

      {saliencyOpt ? (
        <div className="px-4 pt-2">
          <div className="text-[11px] mb-1 text-secondary">
            网络此刻整体在看K线的哪一段 — 横轴=距今天数(左旧右新), 柱越高=打分时越关注那一段
          </div>
          <Chart height={120} option={saliencyOpt} />
        </div>
      ) : null}

    </div>
  )
}
