/**
 * 模型库列表(阶段1 改版): 合计条 + 工具栏(筛选/搜索/排序/视图切换) + 表格·卡片双视图。
 *
 * 阶段1 是**纯前端**改版, 只用现有接口能给到的字段; 净值迷你图、跑赢大盘/超额、
 * 跟随人数三列在阶段2 接上 `runtime_summary` 后才画出来 —— 接口没给到之前不用别的
 * 口径冒充, 相应的列干脆不画。
 *
 * 生命周期按钮、mutation 与 toast 文案全部从原 `pages/Models.tsx` 逐字迁来, 只是
 * 从每张卡片里挪进了行尾「⋯」弹层(17 个上架模型平铺按钮时一行放不下)。
 *
 * 模型名用真实 `<Link>` 而不是纯 onClick —— 整行/整卡仍然点哪都能进详情页(保留
 * onClick), 但只有 <a> 元素才支持中键新标签页打开、右键复制链接; onClick 内联
 * stopPropagation 防止点名字时触发两次导航。
 */
import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { MarketGateBar } from '@/components/MarketGateBar'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { InfoPopover } from '@/components/InfoPopover'
import { KpiTile } from '@/components/models/KpiTile'
import { Sparkline } from '@/components/models/Sparkline'
import { toast } from '@/components/Toast'
import { api, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { toLocalYMD } from '@/lib/date'
import { DuplicateDialog } from './DuplicateDialog'
import { isCopy, pendingStart } from './duplicate'
import { LifecycleActions } from './LifecycleActions'
import { TrainingRuns } from './TrainingRuns'
import {
  DASH, Dash, DsrBadge, ExcessCell, PboBadge, SOURCE_CN, SourceBadge, StatusBadge,
  capTier, dayDiff, dsrEvaluated, dsrUnknownHint, fmtWinRate, lifecycleOf, money, pctDrawdown, pnlClass, signMoney, signPct,
} from './shared'

const MODELS_PAGE_SIZE = 24

type SortKey = 'return' | 'excess' | 'drawdown' | 'listed_at' | 'sharpe' | 'asset' | 'positions' | 'follow' | 'name'
const SORT_LABEL: [SortKey, string][] = [
  ['return', '实盘收益'], ['excess', '跑赢大盘'], ['drawdown', '最大回撤'], ['listed_at', '上架时间'],
  ['sharpe', '训练夏普'], ['asset', '总资产'], ['positions', '持仓数'], ['follow', '跟随人数'], ['name', '名称'],
]

/** excess / follow 不在这里 —— 它们来自 runtime_summary 而不是 QuantModel, 在组件里单独取值。 */
const SORT_VALUE: Record<Exclude<SortKey, 'excess' | 'follow'>, (m: QuantModel) => number | string> = {
  return: m => (m.live_metrics?.has_live ? m.live_metrics.total_return : -Infinity),
  asset: m => (m.live_metrics?.has_live ? m.live_metrics.total_asset : -Infinity),
  drawdown: m => (m.live_metrics?.has_live ? Math.abs(m.live_metrics.max_drawdown) : -Infinity),
  positions: m => m.live_metrics?.positions ?? -Infinity,
  sharpe: m => m.metrics.sharpe,
  listed_at: m => m.listed_at || '',
  name: m => m.name,
}
const SORT_LABEL_OF: Record<SortKey, string> = Object.fromEntries(SORT_LABEL) as Record<SortKey, string>


const ALIGN_CLS = { left: 'text-left', center: 'text-center', right: 'text-right' } as const
const TABLE_COLS: { label: string; width: number | null; align: keyof typeof ALIGN_CLS; sort: SortKey | null; pad: string }[] = [
  { label: '模型', width: null, align: 'left', sort: 'name', pad: 'px-2' },
  { label: '状态 / 上架', width: 145, align: 'left', sort: 'listed_at', pad: 'px-2' },
  { label: '净值走势(30日)', width: 96, align: 'center', sort: null, pad: 'px-1' },
  { label: '实盘收益', width: 73, align: 'right', sort: 'return', pad: 'px-1.5' },
  { label: '跑赢大盘', width: 76, align: 'right', sort: 'excess', pad: 'px-1.5' },
  { label: '最大回撤', width: 73, align: 'right', sort: 'drawdown', pad: 'px-1.5' },
  { label: '交易 / 胜率', width: 96, align: 'right', sort: null, pad: 'px-1.5' },
  { label: '持仓', width: 43, align: 'right', sort: 'positions', pad: 'px-1' },
  { label: '训练夏普 / DSR', width: 104, align: 'right', sort: 'sharpe', pad: 'px-1' },
  { label: '跟随', width: 43, align: 'right', sort: 'follow', pad: 'px-1' },
  { label: '操作', width: 35, align: 'right', sort: null, pad: 'px-1' },
]

/** 状态徽标下面的副行: 上架日期 · N 天; 归档的写归档前的身世; 试运行的写起点; 其余「未上架」。
 *  副行**不重复徽标已经说了的状态词**(徽标「已上架」+ 副行「已上架 46 天」是同一个词说两遍),
 *  空值不省略, 显示「—」。 */
function ListedText({ m }: { m: QuantModel }) {
  const today = toLocalYMD()
  if (pendingStart(m, today)) return <span>开始日 {m.start_date}</span>
  if (m.status === 'archived') {
    return m.listed_at
      ? <span title={`归档前曾于 ${m.listed_at.slice(0, 10)} 上架(listed_at 归档后仍保留)`}>归档前 曾上架 {m.listed_at.slice(0, 10)}</span>
      : <span className="text-secondary" title="listed_at 为空: 归档前没有上架过, 或存量记录没落上架时间">归档前 未上架</span>
  }
  if (m.listed) {
    if (!m.listed_at) return <span className="cursor-help" title="该模型 listed=true 但 listed_at 是空串(存量记录, 上架时间没落库)">上架日 {DASH}</span>
    const d = dayDiff(m.listed_at.slice(0, 10), today)
    return <span title={`上架于 ${m.listed_at.slice(0, 10)}, 已上架天数按自然日算`}>
      上架 {m.listed_at.slice(0, 10)}{d != null && ` · ${d} 天`}
    </span>
  }
  if (m.status === 'running') {
    return m.trial_started_at
      ? <span title="本轮试运行起点(转入 running 时盖章)">试运行起 {m.trial_started_at.slice(0, 10)}</span>
      : <span className="cursor-help" title="存量试运行模型没有 trial_started_at(该字段上线前就在 running 里)">试运行中 · 起点 {DASH}</span>
  }
  return <span className="text-secondary">未上架</span>
}

/** 跟随人数 —— 来自 runtime_summary 的 `follow`。后端给 source_ok, 这里只翻译, 不自己判定:
 *  数据源读坏了显示「—」+ 原因, 不拿 0 冒充"没人跟"。 */
function FollowCell({ rt, loading, error }: {
  rt?: { follow: { followers: number; source_ok: boolean } }; loading: boolean; error: boolean
}) {
  if (loading) return <span className="text-[10px] text-muted">…</span>
  if (error) return <Dash why="运行摘要接口加载失败, 跟随人数取不到" />
  if (!rt) return <Dash why="运行摘要里没有该模型的记录" />
  if (rt.follow.source_ok === false) return <Dash why="跟随数据源读取失败" />
  return <span title="当前跟随该模型的用户数(runtime_summary.follow.followers)">{rt.follow.followers}</span>
}

function CopyBadge({ m }: { m: QuantModel }) {
  return isCopy(m) ? <span title={`原模型 ${m.lineage?.duplicated_from} · 仅手动上架`}
    className="shrink-0 rounded border border-border px-1 text-[10px] text-secondary">副本</span> : null
}

export function Models() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const q = useQuery({ queryKey: QK.models, queryFn: () => api.models() })
  // 合计条的今日盈亏来自 /api/models/accounts(只覆盖上架模型)。**只查一次不轮询** ——

  // 真源), 这里拉 accounts 仅仅因为 today_pnl 只有那个接口算。
  const accQ = useQuery({ queryKey: QK.modelAccounts, queryFn: () => api.modelAccounts(), staleTime: 60_000 })
  // 阶段2: 逐日盯市权益(迷你图)与同期市场超额。后端全量扫描较重且自带 60s 缓存,
  // 这里 staleTime 取同量级, **不轮询** —— 列表页不需要秒级新鲜度。
  // 单独一个查询而不是并进 models(): 它慢得多, 并进去会拖慢整张表的首屏。
  const rtQ = useQuery({
    queryKey: QK.modelsRuntimeSummary,
    queryFn: () => api.modelsRuntimeSummary({ equity_points: 30 }),
    staleTime: 60_000,
  })
  /** id → 运行摘要。查询失败/未回来时为空 Map, 相关列显示占位而不是让整页失败。 */
  const rtItems = rtQ.data?.items
  const rtMap = useMemo(() => {
    const m = new Map<string, NonNullable<typeof rtItems>[number]>()
    for (const it of rtItems ?? []) m.set(it.id, it)
    return m
  }, [rtItems])

  const all = useMemo(() => q.data?.models ?? [], [q.data])
  const [status, setStatus] = useState<'all' | 'listed' | 'running' | 'candidate' | 'archived'>('all')
  const [source, setSource] = useState('')
  const [kw, setKw] = useState('')
  const [sortKey, setSortKey] = useState<SortKey>('return')
  const [sortDir, setSortDir] = useState(-1)
  const [view, setView] = useState<'table' | 'cards'>('table')
  const [page, setPage] = useState(0)
  const [copyFor, setCopyFor] = useState<QuantModel | null>(null)
  const [created, setCreated] = useState<string[]>([])
  const [opsFor, setOpsFor] = useState<QuantModel | null>(null)
  const [showEvolveCfg, setShowEvolveCfg] = useState(false)
  const [showMore, setShowMore] = useState(false)
  const [confirmPurge, setConfirmPurge] = useState(false)
  const [evoCfg, setEvoCfg] = useState({ generations: 6, population: 16, keep_top: 3, days: 180, initial_capital: 30000, pool: [] as string[] })

  const counts = useMemo(() => ({
    all: all.filter(m => m.status !== 'archived').length,
    listed: all.filter(m => lifecycleOf(m) === 'listed').length,
    running: all.filter(m => lifecycleOf(m) === 'running').length,
    candidate: all.filter(m => lifecycleOf(m) === 'candidate').length,
    archived: all.filter(m => lifecycleOf(m) === 'archived').length,
  }), [all])
  const srcCounts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const m of all) if (m.status !== 'archived') c[m.source] = (c[m.source] || 0) + 1
    return c
  }, [all])

  const filtered = useMemo(() => {
    const s = kw.trim().toLowerCase()
    const out = all.filter(m => {
      if (status === 'all' ? lifecycleOf(m) === 'archived' : lifecycleOf(m) !== status) return false
      if (source && m.source !== source) return false
      if (s && !`${m.name} ${m.id} ${m.genome.strategy_id}`.toLowerCase().includes(s)) return false
      return true
    })
    // 「跑赢大盘」「跟随人数」不在 QuantModel 上(来自 runtime_summary), 单独取值;
    // 不可解读(null/暴露未知/基准不可用/跟随数据源读取失败)一律 -Infinity 排最后,
    // 与"无实盘"同处理。
    const f: (m: QuantModel) => number | string = sortKey === 'excess'
      ? m => {
          const b = rtMap.get(m.id)?.benchmark
          if (!b || b.excess == null || b.excess_status === 'unavailable'
              || b.excess_status === 'exposure_unknown') return -Infinity
          return b.excess
        }
      : sortKey === 'follow'
      ? m => {
          const fo = rtMap.get(m.id)?.follow
          return !fo || fo.source_ok === false ? -Infinity : fo.followers
        }
      : SORT_VALUE[sortKey]
    return out.sort((a, b) => {
      if (created.length) {
        const i = created.indexOf(a.id), j = created.indexOf(b.id)
        if (i !== j) return i === -1 ? 1 : j === -1 ? -1 : i - j
      }
      const x = f(a), y = f(b)
      if (x === y) return a.name < b.name ? -1 : 1
      return (x < y ? -1 : 1) * sortDir
    })
  }, [all, status, source, kw, sortKey, sortDir, rtMap, created])

  const pages = Math.max(1, Math.ceil(filtered.length / MODELS_PAGE_SIZE))
  const pageSafe = Math.min(page, pages - 1)
  const models = filtered.slice(pageSafe * MODELS_PAGE_SIZE, (pageSafe + 1) * MODELS_PAGE_SIZE)
  const refresh = () => qc.invalidateQueries({ queryKey: QK.models })

  // ===== mutations(逐字迁自原 Models.tsx, toast 文案未动) =====
  const evolve = useMutation({
    mutationFn: () => api.modelsEvolve({ ...evoCfg, pool: evoCfg.pool.length ? evoCfg.pool : undefined }),
    onSuccess: () => { toast('训练已在后台开始, 进度看下方「训练记录」面板', 'success'); setShowEvolveCfg(false); qc.invalidateQueries({ queryKey: QK.evolveRuns }) },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const runDaily = useMutation({
    mutationFn: () => api.modelsRunDaily(),
    onSuccess: (r) => { toast(`已运行 ${r.ran} 个上架模型的当日买卖`, 'success'); refresh() },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const purge = useMutation({
    mutationFn: (ids: string[]) => api.modelsPurgeArchived(ids),
    onSuccess: (r) => {
      toast(r.skipped ? `已删除 ${r.deleted} 个, 跳过 ${r.skipped} 个(状态已变化, 见模型列表)` : `已删除 ${r.deleted} 个已归档模型`,
        r.skipped ? 'error' : 'success')
      setConfirmPurge(false); setPage(0); refresh()
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const cleanup = useMutation({
    mutationFn: () => api.modelsCleanup(),
    onSuccess: (r) => { toast(`已清理 ${r.removed} 个空模型`, 'success'); refresh() },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  // 从文件导入模型: 备份快照 / export_all_models 导出 / 旧平台包。
  // 后端自动识别格式; 默认跳过库里已有的 id, 免得恢复备份时覆盖正在跑的模型。
  const importFile = useMutation({
    mutationFn: (payload: Record<string, unknown>) => api.modelsImport(payload),
    onSuccess: (r) => {
      const skipped = r.skipped ? `,跳过已存在 ${r.skipped} 个` : ''
      const failed = r.failed ? `,失败 ${r.failed} 个` : ''
      toast(`已导入 ${r.imported} 个模型${skipped}${failed}`, r.failed ? 'error' : 'success')
      refresh()
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const pickModelFile = () => {
    const el = document.createElement('input')
    el.type = 'file'
    el.accept = '.json,application/json'
    el.onchange = async () => {
      const f = el.files?.[0]
      if (!f) return
      try {
        importFile.mutate(JSON.parse(await f.text()))
      } catch {
        toast('文件不是合法的 JSON', 'error')
      }
    }
    el.click()
  }

  const STRATS = [
    { id: 'news_ai_fusion', name: '新闻AI×因子融合' },
    { id: 'low_turnover_boards', name: '缩量连板' },
    { id: 'consecutive_limit_ups', name: '连板' },
    { id: 'broken_board_recovery', name: '断板反包' },
    { id: 'high_turnover_surge', name: '高换手拉升' },
  ]

  // ===== 合计条 =====
  const accItems = accQ.data?.items ?? []
  const listedModels = all.filter(m => m.listed)
  const sumAsset = accItems.reduce((s, a) => s + a.total_asset, 0)
  const sumPnl = accItems.reduce((s, a) => s + a.total_pnl, 0)
  const sumCapital = accItems.reduce((s, a) => s + a.initial_capital, 0)
  const todayCov = accItems.filter(a => a.today_pnl != null)
  const sumToday = todayCov.reduce((s, a) => (a.today_pnl == null ? s : s + a.today_pnl), 0)

  const goDetail = (id: string) => navigate(`/models/${id}`)
  /** 表头点击: 换列首次为降序(排行榜习惯), 同列再点切换方向。改的是与工具栏下拉
   *  同一份 state, 下拉与「升序/降序」按钮会跟着变。 */
  const clickSort = (k: SortKey) => {
    setCreated([])
    if (sortKey === k) setSortDir(d => -d)
    else { setSortKey(k); setSortDir(-1) }
  }

  return (
    <div className="flex flex-col h-full">
      {opsFor && <OpsModal m={opsFor} onClose={() => setOpsFor(null)}
        onCopy={() => { setCopyFor(opsFor); setOpsFor(null) }} />}
      {copyFor && <DuplicateDialog model={copyFor} models={all} holidays={q.data?.market_holidays ?? []}
        onClose={() => setCopyFor(null)} onCreated={ids => {
          setCopyFor(null)
          setStatus('all'); setSource(''); setKw(''); setPage(0); setCreated(ids)
          toast(`已创建 ${ids.length} 个副本`, 'success')
          refresh()
          qc.invalidateQueries({ queryKey: QK.modelsRuntimeSummary })
        }} />}
      <ConfirmDialog
        open={confirmPurge}
        title={`永久删除当前列出的 ${filtered.length} 个已归档模型?`}
        description={(
          <>
            <b className="text-danger">不可恢复</b>。将删除这些模型的定义、基因参数和回测指标:
            <div className="mt-1.5 max-h-28 overflow-auto rounded bg-base px-2 py-1 text-[11px] text-foreground">
              {filtered.slice(0, 12).map(m => <div key={m.id} className="truncate">{m.name}</div>)}
              {filtered.length > 12 && <div className="text-secondary">…等共 {filtered.length} 个</div>}
            </div>
            <div className="mt-1.5">只会删除「已归档」的; 删除时若有模型已被重新启用或上架, 会自动跳过。
              它们名下的模拟账户与交割记录文件<b className="text-foreground">不会随之清除</b>, 只是不再出现在模型列表里。</div>
          </>
        )}
        confirmText={`永久删除 ${filtered.length} 个`}
        danger
        pending={purge.isPending}
        onConfirm={() => purge.mutate(filtered.map(m => m.id))}
        onCancel={() => setConfirmPurge(false)}
      />
      {showEvolveCfg && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/40" onClick={() => setShowEvolveCfg(false)}>
          <div className="w-[min(92vw,460px)] rounded-card border border-border bg-surface p-5 space-y-3" onClick={e => e.stopPropagation()}>
            <div className="text-sm font-semibold text-foreground">进化训练参数</div>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <label className="space-y-1"><span className="text-secondary">代数(1-12)</span>
                <input type="number" min={1} max={12} value={evoCfg.generations} onChange={e => setEvoCfg({ ...evoCfg, generations: +e.target.value })}
                  className="h-9 w-full px-2 rounded-lg bg-base ring-1 ring-border/40" /></label>
              <label className="space-y-1"><span className="text-secondary">种群(6-30)</span>
                <input type="number" min={6} max={30} value={evoCfg.population} onChange={e => setEvoCfg({ ...evoCfg, population: +e.target.value })}
                  className="h-9 w-full px-2 rounded-lg bg-base ring-1 ring-border/40" /></label>
              <label className="space-y-1"><span className="text-secondary">保留最优(1-10)</span>
                <input type="number" min={1} max={10} value={evoCfg.keep_top} onChange={e => setEvoCfg({ ...evoCfg, keep_top: +e.target.value })}
                  className="h-9 w-full px-2 rounded-lg bg-base ring-1 ring-border/40" /></label>
              <label className="space-y-1"><span className="text-secondary">回测窗口(天)</span>
                <input type="number" min={60} max={1500} value={evoCfg.days} onChange={e => setEvoCfg({ ...evoCfg, days: +e.target.value })}
                  className="h-9 w-full px-2 rounded-lg bg-base ring-1 ring-border/40" /></label>
              <label className="space-y-1 col-span-2"><span className="text-secondary">资金档</span>
                <select value={evoCfg.initial_capital} onChange={e => setEvoCfg({ ...evoCfg, initial_capital: +e.target.value })}
                  className="h-9 w-full px-2 rounded-lg bg-base ring-1 ring-border/40">
                  {[10000,20000,30000,50000,80000,100000,120000,150000,200000,220000,250000,300000,360000,450000,500000,550000,600000,1000000].map(c => <option key={c} value={c}>{c / 10000}万</option>)}
                </select></label>
            </div>
            <div>
              <div className="text-xs text-secondary mb-1">策略池(不选=全部)</div>
              <div className="flex flex-wrap gap-1.5">
                {STRATS.map(st => {
                  const on = evoCfg.pool.includes(st.id)
                  return <button key={st.id} onClick={() => setEvoCfg({ ...evoCfg, pool: on ? evoCfg.pool.filter(x => x !== st.id) : [...evoCfg.pool, st.id] })}
                    className={`px-2 py-1 rounded text-[11px] ${on ? 'bg-accent text-white' : 'bg-base ring-1 ring-border/40 text-secondary'}`}>{st.name}</button>
                })}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button onClick={() => setShowEvolveCfg(false)} className="h-9 px-4 rounded-lg border border-border text-xs">取消</button>
              <button onClick={() => evolve.mutate()} disabled={evolve.isPending}
                className="h-9 px-4 rounded-lg bg-accent text-white text-xs font-semibold disabled:opacity-50">
                {evolve.isPending ? '启动中…' : '开始训练'}
              </button>
            </div>
          </div>
        </div>
      )}

      <PageHeader title="量化模型" subtitle="策略基因 + 真实回测 + 防过拟合(DSR/PBO)· 上架后平台自动运行" />
      <MarketGateBar />

      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="mx-auto max-w-7xl space-y-4">
          {/* 合计条 */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            {/* 加载中显示「…」而不是 counts 的 0 —— `all` 在接口回来前是空数组, 直接渲染
                会得到「0 / 0 / 0 / 0」「共 0 个模型」, 而这一页所有数字都是照着读的事实,
                没人会把 0 读成"还没加载"。后三块 KpiTile 一直是这么写的, 这块漏了。 */}
            <KpiTile label="上架 / 试运行 / 候选 / 归档"
              value={q.isLoading ? '…' : q.isError ? '加载失败' : `${counts.listed} / ${counts.running} / ${counts.candidate} / ${counts.archived}`}
              cls={q.isError ? 'text-danger' : undefined}
              sub={q.isLoading ? '…' : q.isError ? '模型列表接口请求失败, 数字不可信' : `共 ${all.length} 个模型`}
              title="按生命周期计数(status+listed 综合, 与后端状态机一致): 归档→已归档; listed=true→已上架; 其余取 status。" />
            <KpiTile label="上架模型合计总资产" emphasis
              value={accQ.isLoading ? '…' : accQ.isError ? '加载失败' : money(sumAsset)}
              cls={accQ.isError ? 'text-danger' : undefined}
              sub={accQ.isError ? 'accounts 接口请求失败, 合计数字不可信' : (q.isLoading || accQ.isLoading) ? '…' : `覆盖 ${accItems.length}/${listedModels.length} 个上架模型`}
              title="合计总资产 = Σ /api/models/accounts 的 total_asset(总资产 = 现金 + 持仓盯市值)。该接口只覆盖已上架模型。" />
            <KpiTile label="合计累计盈亏" emphasis
              value={accQ.isLoading ? '…' : accQ.isError ? '加载失败' : signMoney(sumPnl)}
              cls={accQ.isError ? 'text-danger' : pnlClass(sumPnl)}
              sub={accQ.isError ? 'accounts 接口请求失败, 合计数字不可信' : `相对合计本金 ${money(sumCapital)}`}
              title="累计盈亏 = Σ(当前总资产 − 初始资金)。" />
            <KpiTile label="合计今日盈亏"
              value={accQ.isLoading ? '…' : accQ.isError ? '加载失败' : todayCov.length ? signMoney(sumToday) : DASH}
              cls={accQ.isError ? 'text-danger' : todayCov.length ? pnlClass(sumToday) : 'text-secondary'}
              sub={accQ.isError ? 'accounts 接口请求失败, 合计数字不可信'
                : accQ.isLoading ? '…'
                : `覆盖 ${todayCov.length}/${accItems.length} 个模型${todayCov[0]?.today_pnl_base_date ? ` · 基线 ${todayCov[0].today_pnl_base_date}` : ''}`}
              title="今日盈亏 = Σ(当前总资产 − 上一交易日收盘权益快照)。没有基线快照的模型不计入, 不用 0 顶替。" />
          </div>

          {/* 工具栏 */}
          <div className="rounded-card border border-border bg-surface p-3 space-y-2.5">
            <div className="flex flex-wrap items-center gap-1.5">
              {/* 第一个 chip 叫**未归档**而不是「全部」: counts.all 数的是 status!==archived,
                  字面写「全部」就会和 KPI 副行「共 31 个模型」当场打架(31 = 未归档 18 +
                  归档 13)。内部 key 仍是 'all'(筛选语义没变), 只改给人看的字。
                  加载中 chip 不带括号计数 —— 同上, 空数组算出来的 (0) 是假事实。 */}
              {/* 计数为 0 的 chip 禁用(点了只会得到一张空表); 当前选中的除外 —— 选中后
                  该状态被操作清空时还得能点回去/切走, 不能把自己锁死。来源 chip 同理。 */}
              {([['all', '未归档', counts.all], ['listed', '已上架', counts.listed], ['running', '试运行中', counts.running],
                 ['candidate', '候选', counts.candidate], ['archived', '归档', counts.archived]] as const).map(([k, text, n]) => {
                const empty = !q.isLoading && n === 0 && status !== k
                return (
                  <button key={k} onClick={() => { setStatus(k); setPage(0) }} disabled={empty}
                    title={empty ? '没有该状态的模型' : undefined}
                    className={`h-7 px-2.5 rounded text-xs disabled:cursor-not-allowed disabled:opacity-40 ${status === k ? 'bg-accent text-white' : 'border border-border text-secondary hover:bg-base'}`}>
                    {q.isLoading ? text : `${text}(${n})`}
                  </button>
                )
              })}
              {status === 'archived' && filtered.length > 0 && (
                <button onClick={() => setConfirmPurge(true)}
                  title="永久删除当前列出的全部已归档模型(会先弹窗确认)"
                  className="h-7 rounded border border-danger/50 px-2.5 text-xs text-danger hover:bg-danger/10">
                  删除已归档({filtered.length})
                </button>
              )}
              <span className="mx-1 h-4 w-px bg-border" />
              {Object.keys(srcCounts).sort().map(s => {
                const empty = !q.isLoading && srcCounts[s] === 0 && source !== s
                return (
                  <button key={s} onClick={() => { setSource(source === s ? '' : s); setPage(0) }} disabled={empty}
                    title={empty ? '没有该来源的模型' : undefined}
                    className={`h-7 px-2.5 rounded text-xs disabled:cursor-not-allowed disabled:opacity-40 ${source === s ? 'bg-accent text-white' : 'border border-dashed border-border text-secondary hover:bg-base'}`}>
                    {SOURCE_CN[s] || s}{q.isLoading ? '' : `(${srcCounts[s]})`}
                  </button>
                )
              })}
              {/* 来源/搜索筛选是**独立于状态 chip** 的另一维, 点状态 chip 不清它(切状态时
                  丢掉来源筛选更难用)。代价是页面可能显示着「未归档」却只列 4 行, 之前没有
                  任何地方说明少掉的行去哪了 —— 这个按钮就是那句说明, 同时是清空的出口。 */}
              {(source !== '' || kw.trim() !== '') && (
                <button onClick={() => { setSource(''); setKw(''); setPage(0) }}
                  title="清空来源与搜索筛选(状态筛选不动)"
                  className="h-7 rounded border border-warning/50 bg-warning/10 px-2.5 text-xs text-warning hover:bg-warning/20">
                  清空筛选({[source && `来源 ${SOURCE_CN[source] || source}`, kw.trim() && `搜索 "${kw.trim()}"`].filter(Boolean).join(' · ')})
                </button>
              )}
              <InfoPopover label={<span className="text-[11px]">生命周期</span>} title="模型生命周期(与后端状态机一致)" width={340}>
                <p>
                  <span className="font-medium text-blue-700 dark:text-blue-400">候选</span>(训练/进化产出, 待挑选)
                  <span className="mx-1 text-secondary/50">→ 开始试运行 →</span>
                  <span className="font-medium text-amber-800 dark:text-amber-500">试运行中</span>(每日自动交易攒实盘交割, 用户端不可见)
                  <span className="mx-1 text-secondary/50">→ 普通模型满3个交割日自动转正，副本仅手动上架 →</span>
                  <span className="font-medium text-red-700 dark:text-red-400">已上架</span>(用户可见可跟随)
                  <span className="mx-1 text-secondary/50">⇄ 下架回试运行;</span>
                  <span className="font-medium">归档</span>=下架封存(可重新启用)。
                  「基座/进化」是模型出身(固定不变), 不参与以上流转。
                </p>
              </InfoPopover>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input value={kw} onChange={e => { setKw(e.target.value); setPage(0) }} type="search" placeholder="搜索模型名 / id / 策略"
                className="h-8 min-w-[10rem] flex-1 rounded border border-border bg-base px-2 text-xs" />
              <select value={sortKey} onChange={e => { setCreated([]); setSortKey(e.target.value as SortKey) }} title="排序字段"
                className="h-8 rounded border border-border bg-base px-2 text-xs">
                {SORT_LABEL.map(([k, l]) => <option key={k} value={k}>按{l}</option>)}
              </select>
              <button onClick={() => { setCreated([]); setSortDir(d => -d) }} title="切换升序/降序"
                className="h-8 rounded border border-border px-2.5 text-xs hover:bg-base">{sortDir > 0 ? '升序 ▲' : '降序 ▼'}</button>
              <div className="hidden gap-1 rounded-btn bg-elevated p-0.5 md:flex">
                {([['table', '表格'], ['cards', '卡片']] as const).map(([k, l]) => (
                  <button key={k} onClick={() => setView(k)}
                    className={`h-7 px-3 rounded text-xs ${view === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}>{l}</button>
                ))}
              </div>
              <span className="ml-auto" />
              <button onClick={() => setShowEvolveCfg(true)}
                title="配置代数/种群/资金档/策略池后开始遗传搜索训练"
                className="h-8 px-3 rounded bg-accent text-white text-xs">进化训练…</button>
              <button onClick={pickModelFile} disabled={importFile.isPending}
                title="从 JSON 文件导入模型: 备份快照 / 导出的模型包 / 旧平台包(自动识别)。库里已有的 id 会跳过, 不覆盖正在跑的模型。注意备份不含模拟盘账户。"
                className="h-8 px-3 rounded border border-border text-xs hover:bg-base disabled:opacity-50">
                {importFile.isPending ? '导入中…' : '导入模型'}
              </button>
              <div className="relative">
                <button onClick={() => setShowMore(v => !v)}
                  className="h-8 px-3 rounded border border-border text-xs hover:bg-base">更多 ▾</button>
                {showMore && (
                  <>
                    <div className="fixed inset-0 z-40" onClick={() => setShowMore(false)} />
                    <div className="absolute right-0 z-50 mt-1 w-56 rounded-btn border border-border bg-surface p-1 shadow-2xl">
                      <button onClick={() => { setShowMore(false); runDaily.mutate() }} disabled={runDaily.isPending}
                        title="手动触发一次盘后收盘例行(盘后16:30调度器也会自动跑)。做的是: T+1结算 + 持有到期/止损卖出 + 跟随投递。盘中模型的买入不在这里(走实时流), 只有日线策略模型才会在这一步产生买入 —— 当前无在架日线模型。"
                        className="block w-full rounded px-2 py-1.5 text-left text-xs hover:bg-base disabled:opacity-50">
                        {runDaily.isPending ? '运行中…' : '盘后收盘例行'}
                      </button>
                      <button onClick={() => { setShowMore(false); cleanup.mutate() }} disabled={cleanup.isPending}
                        title="清理未上架且0交易0收益的空模型"
                        className="block w-full rounded px-2 py-1.5 text-left text-xs hover:bg-base disabled:opacity-50">
                        {cleanup.isPending ? '清理中…' : '清理空模型'}
                      </button>
                    </div>
                  </>
                )}
              </div>
            </div>
          </div>

          {/* 列表 */}
          {q.isLoading ? (
            <div className="py-10 text-center text-sm text-secondary">加载中…</div>
          ) : q.isError ? (
            <div className="rounded-card border border-danger/30 bg-danger/5 p-10 text-center">
              <div className="mb-1 text-sm text-danger">模型列表加载失败</div>
              <div className="mb-4 text-xs text-secondary">/api/models 请求出错, 不代表没有模型 —— 刷新重试, 或检查后端是否可访问。</div>
              <button onClick={() => qc.invalidateQueries({ queryKey: QK.models })}
                className="h-9 rounded border border-border px-4 text-sm hover:bg-base">重试</button>
            </div>
          ) : models.length === 0 ? (
            <div className="rounded-card border border-border bg-surface p-10 text-center">
              <div className="mb-1 text-sm text-foreground">{all.length ? '没有匹配的模型' : '还没有模型'}</div>
              <div className="mb-4 text-xs text-secondary">
                {all.length ? '换个筛选条件或清空搜索' : '模型由本地训练后用「导入模型」放进来, 或用「进化训练…」产出。'}
              </div>
            </div>
          ) : (
            <>
              {view === 'table' && (
                <div className="hidden overflow-x-auto rounded-card border border-border bg-surface md:block">
                  {/* min-w: 固定布局下窄于 1000px 时窄列已放不下表头/按钮, 此时让外层横向滚动,
                      而不是让内容溢出压到邻列。 */}
                  <table className="w-full min-w-[1000px] table-fixed text-sm">
                    <colgroup>
                      {TABLE_COLS.map(c => <col key={c.label} style={c.width == null ? undefined : { width: c.width }} />)}
                    </colgroup>
                    <thead className="border-b border-border text-xs text-secondary">
                      <tr>
                        {TABLE_COLS.map(c => {
                          const active = c.sort != null && sortKey === c.sort
                          return (
                            <th key={c.label} className={`${c.pad} py-2.5 ${ALIGN_CLS[c.align]}`}
                              aria-sort={active ? (sortDir > 0 ? 'ascending' : 'descending') : undefined}>
                              {c.sort ? (
                                <button type="button" onClick={() => clickSort(c.sort!)}
                                  title={`按${SORT_LABEL_OF[c.sort]}排序, 再点切换升降序`}
                                  className={`inline-flex items-center gap-0.5 hover:text-foreground ${active ? 'text-foreground' : ''}`}>
                                  {c.label}
                                  {active && <span className="text-[9px]" aria-hidden>{sortDir > 0 ? '▲' : '▼'}</span>}
                                </button>
                              ) : c.label}
                            </th>
                          )
                        })}
                      </tr>
                    </thead>
                    <tbody>
                      {models.map(m => {
                        const waiting = pendingStart(m, toLocalYMD())
                        const lm = waiting ? null : m.live_metrics
                        const rt = waiting ? undefined : rtMap.get(m.id)
                        return (
                          <tr key={m.id} onClick={() => goDetail(m.id)}
                            className="cursor-pointer border-t border-border/40 hover:bg-base/50">
                            <td className="min-w-0 px-2 py-2.5">
                              <div className="flex items-center gap-1.5">
                                <Link to={`/models/${m.id}`} onClick={e => e.stopPropagation()} title={m.name}
                                  className="min-w-0 truncate font-medium text-foreground hover:underline">{m.name}</Link>
                                <CopyBadge m={m} />
                                <SourceBadge source={m.source} />
                              </div>
                              <div className="mt-0.5 text-[11px] text-secondary">
                                {m.genome.strategy_id} · {capTier(m.initial_capital)} · <span className="font-mono">{m.id}</span>
                              </div>
                            </td>
                            <td className="px-2">
                              <StatusBadge m={m} />
                              <div className="mt-0.5 text-[11px] text-secondary"><ListedText m={m} /></div>
                            </td>
                            <td className="px-1 text-center">
                              {rtQ.isLoading
                                ? <span className="text-[10px] text-muted">…</span>
                                : <Sparkline points={rt?.equity.curve ?? []}
                                    title={rt?.equity.points
                                      ? `逐日盯市权益 ${rt.equity.first_date} ~ ${rt.equity.last_date}(${rt.equity.points} 个交易日)`
                                      : '该模型还没有逐日权益快照'} />}
                            </td>
                            <td className="px-1.5 text-right">
                              {lm?.has_live ? (
                                <>
                                  <div className={`font-mono ${pnlClass(lm.total_return)}`}
                                    title={`实盘收益率 = live_metrics.total_return = total_pnl ÷ 初始资金 ${money(m.initial_capital)}`}>
                                    {signPct(lm.total_return)}
                                  </div>
                                  <div className={`text-[11px] font-mono ${pnlClass(lm.total_pnl ?? 0)}`}>{signMoney(lm.total_pnl ?? 0)}</div>
                                </>
                              ) : <Dash why="该模型还没有实盘成交(live_metrics.has_live=false), 那里的 0 是字段默认值不是量出来的" />}
                            </td>
                            <td className="px-1.5 text-right">
                              {rtQ.isError
                                ? <Dash why="运行摘要接口加载失败, 超额取不到" />
                                : <ExcessCell b={rt?.benchmark} />}
                            </td>
                            <td className="px-1.5 text-right font-mono text-secondary">
                              {lm?.has_live ? pctDrawdown(lm.max_drawdown) : <Dash why="无实盘成交" />}
                            </td>
                            <td className="px-1.5 text-right font-mono"
                              title={lm?.has_live && lm.n_trades === 0 ? '还没有平仓记录, 算不出胜率 —— win_rate 里的 0 是字段默认值' : undefined}>
                              {lm?.has_live ? `${lm.n_trades} / ${fmtWinRate(lm.win_rate, lm.n_trades)}` : <Dash why="无实盘成交" />}
                            </td>
                            <td className="px-1 text-right font-mono">{lm?.has_live ? lm.positions : <Dash why="无实盘成交" />}</td>
                            <td className="px-1 text-right">
                              {/* 「状态未知」不占一整个徽标(存量模型整列都是它, 零信息量), 收成夏普后的
                                  「?」, 说明挂 title; 有结论的(算过 / 没量过)照旧出徽标。卡片与详情页有空间, 不动。 */}
                              <div className="font-mono">
                                {m.metrics.sharpe.toFixed(2)}
                                {m.dsr_applicable !== false && dsrEvaluated(m.metrics) === null && (
                                  <span className="ml-1 cursor-help text-[10px] text-secondary" title={dsrUnknownHint(m.metrics.n_trials)}>?</span>
                                )}
                              </div>
                              {(m.dsr_applicable === false || dsrEvaluated(m.metrics) !== null || m.metrics.pbo != null) && (
                                <div className="mt-0.5 flex flex-wrap justify-end gap-1">
                                  {(m.dsr_applicable === false || dsrEvaluated(m.metrics) !== null) && <DsrBadge m={m.metrics} applicable={m.dsr_applicable !== false} />}
                                  <PboBadge m={m.metrics} />
                                </div>
                              )}
                            </td>
                            <td className="px-1 text-right font-mono">
                              <FollowCell rt={rtMap.get(m.id)} loading={rtQ.isLoading} error={rtQ.isError} />
                            </td>
                            <td className="px-1 text-right">
                              <button onClick={e => { e.stopPropagation(); setOpsFor(m) }}
                                title="生命周期操作: 复制模型 / 回测评估 / 试运行 / 上架 / 下架 / 归档 / 删除"
                                className="h-7 rounded border border-border px-1.5 text-xs hover:bg-base">⋯</button>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {/* 卡片: <768px 自动使用; 桌面可手动切换 */}
              <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3 ${view === 'table' ? 'md:hidden' : ''}`}>
                {models.map(m => {
                  const waiting = pendingStart(m, toLocalYMD())
                  const lm = waiting ? null : m.live_metrics
                  return (
                    <div key={m.id} onClick={() => goDetail(m.id)}
                      className="cursor-pointer rounded-card border border-border bg-surface p-3 hover:border-accent/40">
                      <div className="flex flex-wrap items-start gap-1.5">
                        <Link to={`/models/${m.id}`} onClick={e => e.stopPropagation()}
                          className="min-w-0 flex-1 text-sm font-medium text-foreground hover:underline">{m.name}</Link>
                        <CopyBadge m={m} /><StatusBadge m={m} /><SourceBadge source={m.source} />
                      </div>
                      <div className="mt-0.5 text-[10px] text-secondary">
                        <ListedText m={m} /> · {capTier(m.initial_capital)} · {m.genome.strategy_id}
                      </div>
                      <div className="mt-2 flex justify-center">
                        <Sparkline points={waiting ? [] : rtMap.get(m.id)?.equity.curve ?? []} width={200} height={34}
                          title={rtMap.get(m.id)?.equity.points
                            ? `逐日盯市权益(${rtMap.get(m.id)!.equity.points} 个交易日)` : undefined} />
                      </div>

                      <div className="mt-2 grid grid-cols-3 gap-2 text-center text-[11px]">
                        <div><div className="text-[10px] text-secondary">实盘收益</div>
                          <div className={`font-mono text-base font-semibold ${lm?.has_live ? pnlClass(lm.total_return) : ''}`}>
                            {lm?.has_live ? signPct(lm.total_return) : <Dash why="无实盘成交" />}</div></div>
                        <div><div className="text-[10px] text-secondary">累计盈亏</div>
                          <div className={`font-mono text-sm font-medium ${lm?.has_live ? pnlClass(lm.total_pnl ?? 0) : ''}`}>
                            {lm?.has_live ? signMoney(lm.total_pnl ?? 0) : <Dash why="无实盘成交" />}</div></div>
                        <div><div className="text-[10px] text-secondary">最大回撤</div>
                          <div className="font-mono text-secondary">{lm?.has_live ? pctDrawdown(lm.max_drawdown) : <Dash why="无实盘成交" />}</div></div>
                        <div title={lm?.has_live && lm.n_trades === 0 ? '还没有平仓记录, 算不出胜率 —— win_rate 里的 0 是字段默认值' : undefined}>
                          <div className="text-[10px] text-secondary">交易 / 胜率</div>
                          <div className="font-mono">{lm?.has_live ? `${lm.n_trades} / ${fmtWinRate(lm.win_rate, lm.n_trades)}` : <Dash why="无实盘成交" />}</div></div>
                        <div><div className="text-[10px] text-secondary">持仓</div>
                          <div className="font-mono">{lm?.has_live ? lm.positions : <Dash why="无实盘成交" />}</div></div>
                        <div><div className="text-[10px] text-secondary">跟随</div>
                          <div className="font-mono"><FollowCell rt={rtMap.get(m.id)} loading={rtQ.isLoading} error={rtQ.isError} /></div></div>
                        <div><div className="text-[10px] text-secondary">跑赢大盘</div>
                          <div><ExcessCell b={waiting ? undefined : rtMap.get(m.id)?.benchmark} /></div></div>
                        <div><div className="text-[10px] text-secondary">训练夏普</div>
                          <div className="font-mono">{m.metrics.sharpe.toFixed(2)}</div></div>
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-1">
                        <DsrBadge m={m.metrics} applicable={m.dsr_applicable !== false} /><PboBadge m={m.metrics} />
                        <button onClick={e => { e.stopPropagation(); setOpsFor(m) }}
                          className="ml-auto h-7 rounded border border-border px-2 text-xs hover:bg-base">⋯</button>
                      </div>
                    </div>
                  )
                })}
              </div>
            </>
          )}

          {/* 分页(长列表不无限下拉) */}
          <div className="flex flex-wrap items-center gap-2 text-xs text-secondary">
            <span>共 {filtered.length} 个 · 点行进入模型详情</span>
            {pages > 1 && (
              <span className="ml-auto flex items-center gap-1.5">
                <button disabled={pageSafe === 0} onClick={() => setPage(p => p - 1)}
                  className="h-7 rounded border border-border px-2.5 hover:bg-base disabled:opacity-40">上一页</button>
                <span>{pageSafe + 1}/{pages}</span>
                <button disabled={pageSafe + 1 >= pages} onClick={() => setPage(p => p + 1)}
                  className="h-7 rounded border border-border px-2.5 hover:bg-base disabled:opacity-40">下一页</button>
              </span>
            )}
          </div>


          <details className="rounded-card border border-border bg-surface p-3">
            <summary className="cursor-pointer text-sm font-semibold text-foreground">
              训练记录 <span className="text-[10px] font-normal text-secondary">进化过程图形化 · 展开后运行中自动刷新</span>
            </summary>
            <div className="mt-3"><TrainingRuns /></div>
          </details>

          {/* 行宽限在 65em(11px 字约 65 字/行): 铺满 1154px 一行上百字, 读到行尾找不回下一行。
              max-w-prose 是 65ch, 中文下 ch 只有半个字宽, 会窄成 ~35 字/行, 所以用 em。 */}
          <div className="max-w-[65em] space-y-1 text-[11px] leading-relaxed text-secondary">
            <p>
              <b>诚实说明:</b>DSR(Deflated Sharpe)会按搜索/试验次数对 Sharpe 打折——越像"从很多组合里挑出来的",
              越难显著。PBO(回测过拟合概率)需多候选对比,进化训练时才会计算。这些标尺是为了不让你被虚高回测骗到。
            </p>
            <p>
              徽标分三态:<b>DSR 0.00</b>=算过、打折后几乎归零(证据最差);<b>DSR 未计算</b>=这条训练路径压根没量;
              <b>DSR 状态未知</b>=三态记录上线前的存量模型,两者分不出来——重新回测一次即可确定。
            </p>
            <p>
              打板类因子的日线信号常不可直接交易(次日跳空),模型指标供研究与模拟盘跟踪,不代表真实可执行收益。
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}

/** 生命周期操作弹层 —— 按钮本体在 LifecycleActions(与详情页页头同一份)。 */
function OpsModal({ m, onClose, onCopy }: { m: QuantModel; onClose: () => void; onCopy: () => void }) {
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/40" onClick={onClose}>
      <div className="w-[min(92vw,420px)] space-y-3 rounded-card border border-border bg-surface p-5" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold text-foreground">{m.name}</span>
          <StatusBadge m={m} />
        </div>
        <div className="flex items-center gap-2 text-xs">
          <Link className="rounded border border-border px-3 py-2" to={`/models/${m.id}`}>查看详情</Link>
          <button onClick={onCopy} className="rounded border border-accent/30 bg-accent/10 px-3 py-2 text-accent">复制模型</button>
        </div>
        <LifecycleActions m={m} onDeleted={onClose} compact />
        {m.note && <div className="text-[11px] text-secondary">{m.note}</div>}
        <div className="flex justify-end">
          <button onClick={onClose} className="h-8 rounded border border-border px-4 text-xs">关闭</button>
        </div>
      </div>
    </div>
  )
}
