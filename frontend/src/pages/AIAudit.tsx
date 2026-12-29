import { Fragment, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { api } from '@/lib/api'

interface AuditItem {
  ts: string; purpose: string; function: string; model: string
  prompt_tokens: number; completion_tokens: number; total_tokens: number
  cost_cny: number; duration_ms: number; request: string; response: string
  ok: boolean; error: string
}

function fetchAudit(params: URLSearchParams) {
  return api.aiAudit<{ items: AuditItem[]; total: number; sum_tokens: number; sum_cost_cny: number; months: string[] }>(params)
}

const PAGE = 30


const TABS = [
  { key: 'records', label: '调用记录' },
  { key: 'cache', label: '响应缓存' },
  { key: 'pricing', label: '价格设置' },
] as const
type TabKey = (typeof TABS)[number]['key']

export function AIAudit() {
  const [tab, setTab] = useState<TabKey>('records')
  const [page, setPage] = useState(0)
  const [fn, setFn] = useState('')
  const [expand, setExpand] = useState('')
  const params = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
  if (fn) params.set('function', fn)
  const q = useQuery({ queryKey: ['ai-audit', page, fn], queryFn: () => fetchAudit(params) })
  const d = q.data
  const pages = Math.max(1, Math.ceil((d?.total ?? 0) / PAGE))

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="AI 审计" subtitle="每次调用 AI 的原因/功能/时间/参数/返回/Token/预计花费" />
      <div className="flex-1 overflow-auto px-5 py-5">
        <div className="max-w-5xl mx-auto space-y-4">
          {/* 统计卡常驻(三个 tab 共用的全局口径) */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Stat label="累计调用" value={String(d?.total ?? 0)} />
            <Stat label="累计 Token" value={(d?.sum_tokens ?? 0).toLocaleString('zh-CN')} />
            <Stat label="预计花费(元)" value={`¥${(d?.sum_cost_cny ?? 0).toFixed(4)}`} sub="按配置单价估算" />
          </div>


          <BudgetPanel />

          {/* 标签分区: 原来三块内容顺序堆叠, 页面越用越长 */}
          <div className="flex items-center gap-1 border-b border-border">
            {TABS.map(t => (
              <button key={t.key} onClick={() => setTab(t.key)}
                className={`h-8 px-3 text-xs -mb-px border-b-2 transition-colors ${
                  tab === t.key
                    ? 'border-accent text-foreground font-medium'
                    : 'border-transparent text-secondary hover:text-foreground'}`}>
                {t.label}
              </button>
            ))}
          </div>

          {tab === 'pricing' && <PricingEditor />}
          {tab === 'cache' && <AiCachePanel />}

          {tab === 'records' && (<>
          <div className="flex items-center gap-2">
            <select value={fn} onChange={e => { setFn(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs text-foreground">
              <option value="">全部功能</option>
              <option value="新闻AI分析">新闻AI分析</option>
              <option value="个股分析">个股分析</option>
              <option value="复盘">复盘</option>
            </select>
            <span className="text-xs text-secondary">共 {d?.total ?? 0} 条</span>
          </div>

          {q.isLoading ? <div className="text-sm text-secondary py-10 text-center">加载中…</div>
          : !d?.items.length ? <div className="rounded-card border border-border bg-surface p-10 text-center text-sm text-secondary">暂无 AI 调用记录(触发新闻分析等 AI 功能后出现)</div>
          : (
            <div className="rounded-card border border-border bg-surface overflow-hidden">
              <table className="w-full text-xs">
                <thead className="bg-base/50 text-secondary">
                  <tr className="text-left">
                    <th className="px-3 py-2 font-medium">时间</th>
                    <th className="px-3 py-2 font-medium">功能 / 原因</th>
                    <th className="px-3 py-2 font-medium">模型</th>
                    <th className="px-3 py-2 font-medium text-right">Token(入/出)</th>
                    <th className="px-3 py-2 font-medium text-right">花费</th>
                    <th className="px-3 py-2 font-medium text-right">耗时</th>
                  </tr>
                </thead>
                <tbody>
                  {d.items.map((it, i) => {
                    const key = it.ts + i
                    return (
                      <>
                        <tr key={key} onClick={() => setExpand(expand === key ? '' : key)}
                          className={`border-t border-border/40 cursor-pointer hover:bg-base/40 ${!it.ok ? 'bg-danger/5' : ''}`}>
                          <td className="px-3 py-2 font-mono text-secondary whitespace-nowrap">{it.ts.replace('T', ' ').slice(5, 19)}</td>
                          <td className="px-3 py-2"><span className="text-foreground">{it.function || '—'}</span><div className="text-[10px] text-muted truncate max-w-[220px]">{it.purpose}</div></td>
                          <td className="px-3 py-2 text-secondary">{it.model}</td>
                          <td className="px-3 py-2 text-right font-mono text-secondary">{it.prompt_tokens}/{it.completion_tokens}</td>
                          <td className="px-3 py-2 text-right font-mono text-accent">¥{it.cost_cny.toFixed(4)}</td>
                          <td className="px-3 py-2 text-right font-mono text-secondary">{it.duration_ms}ms</td>
                        </tr>
                        {expand === key && (
                          <tr key={key + 'x'} className="border-t border-border/20 bg-base/30">
                            <td colSpan={6} className="px-3 py-2 space-y-1.5">
                              {!it.ok && <div className="text-danger text-[11px]">错误: {it.error}</div>}
                              <div><span className="text-muted text-[10px]">请求参数摘要:</span><div className="text-[11px] text-foreground/80 whitespace-pre-wrap break-all">{it.request || '—'}</div></div>
                              <div><span className="text-muted text-[10px]">返回数据摘要:</span><div className="text-[11px] text-foreground/80 whitespace-pre-wrap break-all">{it.response || '—'}</div></div>
                            </td>
                          </tr>
                        )}
                      </>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}

          <div className="flex items-center justify-center gap-2 text-xs">
            <button disabled={page === 0} onClick={() => setPage(p => p - 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">上一页</button>
            <span className="text-secondary">{page + 1} / {pages}</span>
            <button disabled={page + 1 >= pages} onClick={() => setPage(p => p + 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">下一页</button>
          </div>
          </>)}
        </div>
      </div>
    </div>
  )
}

interface CacheItem { key: string; ts: number; model: string; function: string; purpose: string; chars: number; preview: string }

function AiCachePanel() {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [detail, setDetail] = useState<string>('')
  const q = useQuery({
    queryKey: ['ai-cache'],
    queryFn: () => api.aiCache<{ items: CacheItem[]; stats: { entries: number } }>(100),
    enabled: open,
  })
  const refresh = () => qc.invalidateQueries({ queryKey: ['ai-cache'] })
  const del = async (key: string) => { await api.aiCacheDelete(key); refresh() }
  const clearAll = async () => { if (confirm('清空全部 AI 缓存?下次相同请求会重新调用(花钱)。')) { await api.aiCacheClear(); refresh() } }
  const show = async (key: string) => {
    if (detail === key) { setDetail(''); return }
    setDetail(key)
  }
  const items = q.data?.items ?? []

  return (
    <div className="rounded-card border border-border bg-surface">
      <button onClick={() => setOpen(o => !o)} className="btn-wrap w-full flex items-center justify-between px-4 py-2.5 text-sm">
        <span className="font-medium text-foreground">🗄️ AI 响应缓存 <span className="text-xs text-secondary font-normal">相同请求命中缓存不重复花钱(如龙虎榜复盘一天只需一次)</span></span>
        <span className="text-xs text-secondary">{open ? '收起 ▲' : '展开 ▼'}</span>
      </button>
      {open && (
        <div className="border-t border-border/40 p-3 space-y-2">
          <div className="flex items-center gap-2 text-xs">
            <span className="text-secondary">共 {q.data?.stats.entries ?? 0} 条缓存</span>
            <button onClick={refresh} className="h-7 px-2.5 rounded border border-border hover:bg-base">刷新</button>
            <button onClick={clearAll} className="h-7 px-2.5 rounded border border-danger/40 text-danger hover:bg-danger/5 ml-auto">清空缓存</button>
          </div>
          {q.isLoading ? <div className="text-xs text-secondary py-4 text-center">加载中…</div>
          : !items.length ? <div className="text-xs text-secondary py-4 text-center">暂无缓存</div>
          : items.map(it => (
            <div key={it.key} className="rounded border border-border/40 p-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="text-foreground font-medium">{it.function || '—'}</span>
                <span className="text-muted">{it.model}</span>
                <span className="text-muted font-mono">{it.chars}字</span>
                <span className="text-muted ml-auto font-mono">{new Date(it.ts * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })}</span>
                <button onClick={() => show(it.key)} className="text-accent">{detail === it.key ? '收起' : '查看'}</button>
                <button onClick={() => del(it.key)} className="text-danger">删除</button>
              </div>
              {it.purpose && <div className="text-muted mt-0.5 truncate">{it.purpose}</div>}
              {detail === it.key && <CacheDetail cacheKey={it.key} />}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function CacheDetail({ cacheKey }: { cacheKey: string }) {
  const q = useQuery({
    queryKey: ['ai-cache-detail', cacheKey],
    queryFn: () => api.aiCacheDetail<{ content: string }>(cacheKey),
  })
  return (
    <div className="mt-1.5 p-2 rounded bg-base/50 text-[11px] text-foreground/80 whitespace-pre-wrap break-words max-h-64 overflow-auto">
      {q.isLoading ? '加载中…' : (q.data?.content || '—')}
    </div>
  )
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-card border border-border bg-surface p-3">
      <div className="text-[11px] text-secondary">{label}</div>
      <div className="text-lg font-semibold text-foreground mt-0.5">{value}</div>
      {sub && <div className="text-[10px] text-muted mt-0.5">{sub}</div>}
    </div>
  )
}

/** 保持徽标组件类型稳定，避免重渲染时输入框失焦。 */
function SrcTag({ src, k }: { src: Record<string, string>; k: string }) {
  return (
    <span className="text-[10px] text-secondary ml-1">
      {src[k] === 'preference' ? '已自定义' : '默认(环境变量)'}
    </span>
  )
}


function CostSettings() {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<Record<string, unknown> | null>(null)
  const [err, setErr] = useState('')
  const q = useQuery({
    queryKey: ['ai-cost-settings'],
    queryFn: () => api.aiCostSettings<{ values: Record<string, unknown>; source: Record<string, string> }>(),
  })
  const v = (draft ?? q.data?.values ?? {}) as {
    ai_daily_budget_cny?: number; ai_daily_max_calls?: number; ai_deferrable_ratio?: number
    ai_peak_pricing?: boolean; ai_peak_windows?: string
  }
  const src = q.data?.source ?? {}
  const set = (k: string, val: unknown) => { setErr(''); setDraft({ ...(draft ?? q.data?.values ?? {}), [k]: val }) }
  const save = async () => {
    try {
      await api.aiCostSettingsSave(draft)
      setDraft(null); setErr('')
      qc.invalidateQueries({ queryKey: ['ai-cost-settings'] })
      qc.invalidateQueries({ queryKey: ['ai-budget'] })
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    }
  }
  return (
    <div className="mt-3 pt-3 border-t border-border/40">
      <button onClick={() => setOpen(o => !o)} className="text-xs text-accent">
        额度与计价设置 {open ? '▲' : '▾'}
      </button>
      {open && (
        <div className="mt-3 space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            <label className="flex items-center gap-1">
              <span className="text-secondary">日花费上限(元)</span>
              <input type="number" step="0.5" min="0" value={v.ai_daily_budget_cny ?? 0}
                className="w-20 h-7 px-1 rounded border border-border bg-base font-mono"
                onChange={e => set('ai_daily_budget_cny', Number(e.target.value))} />
              <SrcTag src={src} k="ai_daily_budget_cny" />
            </label>
            <label className="flex items-center gap-1">
              <span className="text-secondary">日调用次数上限</span>
              <input type="number" step="100" min="0" value={v.ai_daily_max_calls ?? 0}
                className="w-24 h-7 px-1 rounded border border-border bg-base font-mono"
                onChange={e => set('ai_daily_max_calls', Number(e.target.value))} />
              <SrcTag src={src} k="ai_daily_max_calls" />
            </label>
            <label className="flex items-center gap-1">
              <span className="text-secondary">可延迟任务额度比例</span>
              <input type="number" step="0.05" min="0.05" max="1" value={v.ai_deferrable_ratio ?? 0.6}
                className="w-20 h-7 px-1 rounded border border-border bg-base font-mono"
                onChange={e => set('ai_deferrable_ratio', Number(e.target.value))} />
              <SrcTag src={src} k="ai_deferrable_ratio" />
            </label>
          </div>
          <div className="text-[11px] text-secondary">
            两个上限任一超出即拒绝调用。可延迟任务(新闻积压补跑/历史回填)只能用到
            额度的这个比例, 其余留给交易依赖的调用(盘中打分/个股诊断)。设 0 = 该轴不限。
          </div>

          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 pt-2 border-t border-border/30">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={!!v.ai_peak_pricing}
                onChange={e => set('ai_peak_pricing', e.target.checked)} />
              <span>启用峰谷计费</span>
              <SrcTag src={src} k="ai_peak_pricing" />
            </label>
            <label className="flex items-center gap-1">
              <span className="text-secondary">高峰时段</span>
              <input type="text" value={v.ai_peak_windows ?? ''} placeholder="09:00-12:00,14:00-18:00"
                disabled={!v.ai_peak_pricing}
                className="w-64 h-7 px-2 rounded border border-border bg-base font-mono disabled:opacity-40"
                onChange={e => set('ai_peak_windows', e.target.value)} />
              <SrcTag src={src} k="ai_peak_windows" />
            </label>
          </div>
          <div className="text-[11px] text-secondary">
            目前只有 DeepSeek 分峰谷计费。<b>换成不分峰谷的供应商时把开关关掉</b> ——
            计价与"积压分析挪到空闲时段"会同时停用, 全天按基准价记账。
            多个时段用逗号分隔, 左闭右开(09:00-12:00 含 9:00 不含 12:00), 北京时间。
          </div>

          {err && <div className="text-red-500">{err}</div>}
          {draft && (
            <div className="flex gap-2">
              <button className="h-7 px-3 rounded bg-accent text-white" onClick={save}>保存</button>
              <button className="h-7 px-3 rounded border border-border hover:bg-base"
                onClick={() => { setDraft(null); setErr('') }}>取消</button>
              <span className="text-secondary self-center">保存后立刻生效, 无需重启</span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}



function BudgetPanel() {
  const b = useQuery({
    queryKey: ['ai-budget'],
    refetchInterval: 60_000,
    queryFn: () => api.aiBudget<{
      cost_cny: number; budget_cny: number; cost_pct: number | null
      calls: number; max_calls: number; calls_pct: number | null
      deferrable_blocked: boolean; critical_blocked: boolean
      peak_pricing: boolean; peak_windows: string; price_tier_now: string
      prompt_tokens: number; completion_tokens: number; cache_hit_tokens: number
      calls_without_usage: number; read_error?: string
    }>(),
  })
  const d = b.data
  const bar = (pct: number | null, blocked: boolean) => (
    <div className="h-1.5 rounded bg-base overflow-hidden mt-1">
      <div className={`h-full ${blocked ? 'bg-red-500' : (pct ?? 0) > 60 ? 'bg-amber-500' : 'bg-accent'}`}
        style={{ width: `${Math.min(100, pct ?? 0)}%` }} />
    </div>
  )
  const tierLabel = d?.price_tier_now === 'peak' ? '高峰(2倍价)'
    : d?.price_tier_now === 'flat' ? '未启用峰谷' : '空闲'
  return (
    <div className="rounded-card border border-border bg-surface p-4 mb-3">
      <div className="flex items-center gap-3 flex-wrap text-xs mb-3">
        <span className="font-medium text-sm">今日 AI 额度</span>
        <span className="text-secondary">当前计价档: {tierLabel}
          {d?.peak_pricing && d?.peak_windows ? `(高峰 ${d.peak_windows})` : ''}</span>
        {d?.read_error && (
          <span className="text-red-500">账本读取失败, 闸门保守模式: {d.read_error}</span>)}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
        <div>
          <div className="flex justify-between">
            <span className="text-secondary">花费</span>
            <span className="font-mono">¥{(d?.cost_cny ?? 0).toFixed(2)} / {d?.budget_cny ?? '—'}
              <span className="text-secondary ml-1">({d?.cost_pct ?? 0}%)</span></span>
          </div>
          {bar(d?.cost_pct ?? 0, !!d?.critical_blocked)}
        </div>
        <div>
          <div className="flex justify-between">
            <span className="text-secondary">调用次数</span>
            <span className="font-mono">{d?.calls ?? 0} / {d?.max_calls ?? '—'}
              <span className="text-secondary ml-1">({d?.calls_pct ?? 0}%)</span></span>
          </div>
          {bar(d?.calls_pct ?? 0, !!d?.critical_blocked)}
        </div>
      </div>
      <CostSettings />
      <div className="flex gap-4 flex-wrap mt-3 text-[11px] text-secondary">
        <span>输入 {(d?.prompt_tokens ?? 0).toLocaleString()}
          (命中 {(d?.cache_hit_tokens ?? 0).toLocaleString()})</span>
        <span>输出 {(d?.completion_tokens ?? 0).toLocaleString()}</span>
        {(d?.calls_without_usage ?? 0) > 0 && (
          <span className="text-amber-600 dark:text-amber-400">缺用量回传 {d?.calls_without_usage} 次(花费按0计, 与账单对不上时先查这里)</span>)}
        <span className={d?.deferrable_blocked ? 'text-red-500' : ''}>
          可延迟任务: {d?.deferrable_blocked ? '已拦截' : '正常'}</span>
        <span className={d?.critical_blocked ? 'text-red-500' : ''}>
          交易依赖: {d?.critical_blocked ? '已拦截' : '正常'}</span>
      </div>
    </div>
  )
}


/** 单档价(元/百万token)。cache_in=缓存命中的输入价, 远低于未命中。 */
interface Tier { in: number; out: number; cache_in: number }

interface Pricing { default: { off: Tier; peak: Tier }; models: Record<string, { off: Tier; peak: Tier }>; unit: string }

const BLANK: Tier = { in: 1.5, out: 4.5, cache_in: 0.05 }
const BLANK_PEAK: Tier = { in: 3.0, out: 9.0, cache_in: 0.10 }


function PricingEditor() {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<Record<string, { off: Tier; peak: Tier }>>({})
  const [newModel, setNewModel] = useState('')
  const p = useQuery({
    queryKey: ['ai-pricing'],
    queryFn: () => api.aiPricing<Pricing>(),
  })
  const models = Object.keys(draft).length ? draft : (p.data?.models ?? {})
  const save = async (next: Record<string, { off: Tier; peak: Tier }>) => {
    await api.aiPricingSave(next)
    setDraft({})
    qc.invalidateQueries({ queryKey: ['ai-pricing'] })
    qc.invalidateQueries({ queryKey: ['ai-audit'] })
  }
  /** 改一格: 必须把**整条双档**回传, 否则后端按扁平写法把两档拍平。 */
  const edit = (name: string, tier: 'off' | 'peak', field: keyof Tier, val: number) => {
    const cur = models[name] ?? { off: { ...BLANK }, peak: { ...BLANK_PEAK } }
    setDraft({ ...models, [name]: { ...cur, [tier]: { ...cur[tier], [field]: val } } })
  }
  const Cell = ({ name, tier, field }: { name: string; tier: 'off' | 'peak'; field: keyof Tier }) => (
    <input type="number" step="0.01" value={(models[name]?.[tier]?.[field]) ?? 0}
      className="w-16 h-7 px-1 rounded border border-border bg-base font-mono"
      onChange={e => edit(name, tier, field, Number(e.target.value))} />
  )
  return (
    <div className="rounded-card border border-border bg-surface p-4">
      <button onClick={() => setOpen(v => !v)} className="text-xs text-accent">
        Token 计价设置(峰谷双档) {open ? '▲' : '▾'}
      </button>
      {open && (
        <div className="mt-3 space-y-3 text-xs">
          <div className="text-secondary">
            单位: {p.data?.unit ?? '元/百万token'} · 未配置的模型按默认
            (空闲 输入{p.data?.default?.off?.in ?? 1.5}/输出{p.data?.default?.off?.out ?? 4.5} ·
            高峰 输入{p.data?.default?.peak?.in ?? 3}/输出{p.data?.default?.peak?.out ?? 9})
          </div>
          <div className="text-[11px] text-secondary bg-base/60 rounded px-2 py-1">
            高峰时段由 <span className="font-mono">AI_PEAK_WINDOWS</span> 定义(缺省
            9:00-12:00 / 14:00-18:00 北京时间); 换用没有峰谷计费的供应商时设
            <span className="font-mono"> AI_PEAK_PRICING=false</span>, 计价与调度让路同时关闭。
          </div>
          {Object.keys(models).length > 0 && (
            <div className="grid grid-cols-[11rem_repeat(6,4.5rem)_3rem] gap-1 items-center">
              <span />
              <span className="text-secondary text-center col-span-3">空闲时段</span>
              <span className="text-secondary text-center col-span-3">高峰时段</span>
              <span />
              <span />
              {(['未命中', '命中', '输出'] as const).map(l => (
                <span key={`o-${l}`} className="text-secondary text-center text-[10px]">{l}</span>))}
              {(['未命中', '命中', '输出'] as const).map(l => (
                <span key={`p-${l}`} className="text-secondary text-center text-[10px]">{l}</span>))}
              <span />
              {Object.keys(models).map(name => (
                <Fragment key={name}>
                  <span className="font-mono truncate" title={name}>{name}</span>
                  <Cell name={name} tier="off" field="in" />
                  <Cell name={name} tier="off" field="cache_in" />
                  <Cell name={name} tier="off" field="out" />
                  <Cell name={name} tier="peak" field="in" />
                  <Cell name={name} tier="peak" field="cache_in" />
                  <Cell name={name} tier="peak" field="out" />
                  <button className="text-secondary hover:text-red-500"
                    onClick={() => { const n = { ...models }; delete n[name]; save(n) }}>删除</button>
                </Fragment>
              ))}
            </div>
          )}
          <div className="flex items-center gap-2 pt-1">
            <input placeholder="模型名(含匹配, 如 deepseek-v4-flash)" value={newModel}
              onChange={e => setNewModel(e.target.value)}
              className="w-56 h-7 px-2 rounded border border-border bg-base" />
            <button className="h-7 px-3 rounded border border-border hover:bg-base"
              onClick={() => { if (newModel.trim()) { save({ ...models, [newModel.trim()]: { off: { ...BLANK }, peak: { ...BLANK_PEAK } } }); setNewModel('') } }}>
              添加
            </button>
            {Object.keys(draft).length > 0 && (
              <button className="h-7 px-3 rounded bg-accent text-white" onClick={() => save(draft)}>保存改动</button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
