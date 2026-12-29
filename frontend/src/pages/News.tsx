import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { toast } from '@/components/Toast'
import { api, type NewsItem } from '@/lib/api'

const SENT_CLS: Record<string, string> = {
  利好: 'bg-red-500/15 text-red-400',
  利空: 'bg-green-500/15 text-green-400',
  中性: 'bg-secondary/15 text-secondary',
}

function SentimentBadge({ s }: { s: string }) {
  if (!s) return null
  const cls = SENT_CLS[s] || 'bg-secondary/15 text-secondary'
  return <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${cls}`}>{s}</span>
}

const SOURCE_NAMES: Record<string, string> = {
  eastmoney: '东方财富', cls: '财联社', sina: '新浪财经', wallstcn: '华尔街见闻',
  ths: '同花顺', yuncaijing: '云财经', ifeng: '凤凰新闻', jrj: '金融界', yicai: '第一财经',
}
const CATEGORIES = ['重大政策', '行业动态', '公司公告', '市场异动', '宏观数据', '其他']

/** 股票新闻热度榜 */
function HotStocks() {
  const q = useQuery({ queryKey: ['news-hot'], queryFn: () => api.newsHotStocks(3, 15) })
  const items = q.data?.items ?? []
  if (!items.length) return null
  return (
    <div className="rounded-card border border-border bg-surface p-3.5">
      <div className="text-sm font-semibold text-foreground mb-2">🔥 股票热度榜 <span className="text-[10px] font-normal text-secondary">近3天新闻提及</span></div>
      <div className="space-y-1">
        {items.map((s, i) => (
          <div key={s.code} className="flex items-center justify-between text-xs">
            <span className="min-w-0 truncate">
              <span className={`inline-block w-5 text-center font-mono ${i < 3 ? 'text-red-500 font-bold' : 'text-secondary'}`}>{i + 1}</span>
              <span className="text-foreground">{s.name || s.code}</span>
              <span className="text-[10px] text-secondary ml-1">{s.code}</span>
            </span>
            <span className="shrink-0 flex items-center gap-1.5">
              <span className="text-secondary">{s.count}次</span>
              {s.positive > 0 && <span className="text-red-500">利好{s.positive}</span>}
              {s.negative > 0 && <span className="text-green-600">利空{s.negative}</span>}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

export function News() {
  const qc = useQueryClient()
  const [search, setSearch] = useState('')
  const [sentiment, setSentiment] = useState('')
  const [source, setSource] = useState('')
  const [category, setCategory] = useState('')
  const [analyzed, setAnalyzed] = useState('')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<NewsItem | null>(null)
  const PAGE = 50
  const q = useQuery({
    queryKey: ['news', search, sentiment, source, category, analyzed, page],
    queryFn: () => api.news({ limit: PAGE, offset: page * PAGE, search, sentiment, source, category, analyzed }),
  })
  const items = q.data?.items ?? []
  const total = q.data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE))

  const sync = useMutation({
    mutationFn: () => api.newsSync(),
    onSuccess: (r) => {
      toast(
        r.ai_enabled
          ? `已同步 ${r.total_news} 条快讯,AI 分析 ${r.analyzed} 条`
          : `已同步 ${r.total_news} 条快讯(未配置 DeepSeek,跳过 AI 分析)`,
        'success',
      )
      qc.invalidateQueries({ queryKey: ['news'] })
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const analyzePending = useMutation({
    mutationFn: () => api.newsAnalyzePending(),
    onSuccess: (r) => {
      toast(r.status === 'ok' ? `已补分析 ${r.analyzed} 条, 剩余待分析 ${r.pending} 条` : (r.reason || '失败'), r.status === 'ok' ? 'success' : 'error')
      qc.invalidateQueries({ queryKey: ['news'] })
      qc.invalidateQueries({ queryKey: ['news-hot'] })
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="新闻" subtitle="财联社/东财快讯 · DeepSeek 结构化分析(涉及个股/情绪/理由)· 涨停狙击手核心支柱" />

      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="max-w-6xl mx-auto space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <input value={search} onChange={(e) => { setSearch(e.target.value); setPage(0) }} placeholder="搜索标题/内容"
              className="h-9 flex-1 min-w-40 px-3 rounded border border-border bg-surface text-sm" />
            <select value={sentiment} onChange={(e) => { setSentiment(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded border border-border bg-surface text-sm">
              <option value="">全部情绪</option>
              <option value="利好">利好</option>
              <option value="利空">利空</option>
              <option value="中性">中性</option>
            </select>
            <select value={category} onChange={(e) => { setCategory(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded border border-border bg-surface text-sm">
              <option value="">全部分类</option>
              {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
            <select value={source} onChange={(e) => { setSource(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded border border-border bg-surface text-sm">
              <option value="">全部来源</option>
              <option value="eastmoney">东方财富</option>
              <option value="cls">财联社</option>
              <option value="sina">新浪财经</option>
            </select>
            <select value={analyzed} onChange={(e) => { setAnalyzed(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded border border-border bg-surface text-sm">
              <option value="">全部状态</option>
              <option value="yes">已AI分析</option>
              <option value="no">未分析</option>
            </select>
            <button onClick={() => analyzePending.mutate()} disabled={analyzePending.isPending}
              title="对库中未AI分析的新闻批量补跑DeepSeek分析(每次60条)"
              className="h-9 px-4 rounded border border-border text-sm hover:bg-base disabled:opacity-50">
              {analyzePending.isPending ? '分析中…' : '补跑AI分析'}
            </button>
            <button onClick={() => sync.mutate()} disabled={sync.isPending}
              className="h-9 px-4 rounded bg-accent text-white text-sm disabled:opacity-50">
              {sync.isPending ? '同步中…' : '同步快讯'}
            </button>
          </div>

          <HotStocks />

          {q.data && (
            <div className="text-xs text-secondary">
              共 {q.data.total} 条 · 已 AI 分析 {q.data.analyzed} 条
              {q.data.today_total != null && (
                <span className={`ml-1 font-medium ${(q.data.today_analyzed ?? 0) >= (q.data.today_total ?? 0) * 0.9 ? 'text-bull' : 'text-orange-500'}`}>
                  · 今日覆盖 {q.data.today_analyzed}/{q.data.today_total}
                </span>
              )}
              <span className="text-muted ml-1">· 交易时段新快讯即时分析驱动信号; 夜间/周末余量每小时自动补跑(近48h); "未分析"为历史深存量(付费回填, 按需)</span>
            </div>
          )}

          {q.isLoading ? (
            <div className="text-sm text-secondary py-10 text-center">加载中…</div>
          ) : items.length === 0 ? (
            <div className="rounded-card border border-border bg-surface p-10 text-center">
              <div className="text-sm text-foreground mb-1">还没有快讯</div>
              <div className="text-xs text-secondary mb-4">点「同步快讯」拉取东财 7×24 快讯;配置 DeepSeek 后会自动分析涉及个股与情绪。盘后调度器每日也会自动累积。</div>
              <button onClick={() => sync.mutate()} disabled={sync.isPending}
                className="h-9 px-4 rounded bg-accent text-white text-sm disabled:opacity-50">同步快讯</button>
            </div>
          ) : (
            <>
              {/* 主从双栏(需求⑧): 左紧凑列表 + 右详情, 不再一条条无限下拉 */}
              <div className="grid grid-cols-1 lg:grid-cols-[1fr_1.1fr] gap-3 items-start">
                <div className="rounded-card border border-border bg-surface overflow-hidden">

                  <div className="hidden sm:grid grid-cols-[74px_60px_1fr_86px] gap-2 px-3 py-1.5
                                  border-b border-border bg-base/60 text-[10px] text-muted select-none">
                    <span>时间</span>
                    <span>来源</span>
                    <span>标题 / 关联个股</span>
                    <span className="text-right">情绪 · 状态</span>
                  </div>
                  <div className="divide-y divide-border/50">
                    {items.map((n) => (
                      <NewsRow key={n.id} n={n} active={selected?.id === n.id} onClick={() => setSelected(n)} />
                    ))}
                  </div>
                </div>
                <div className="lg:sticky lg:top-2">
                  {selected ? <NewsDetail n={selected} />
                    : <div className="rounded-card border border-dashed border-border/60 bg-surface/50 p-10 text-center text-xs text-secondary">← 点左侧快讯查看详情、AI 分析与关联个股</div>}
                </div>
              </div>
              <div className="flex items-center justify-center gap-2 text-xs pt-2">
                <button disabled={page === 0} onClick={() => { setPage(p => p - 1); setSelected(null) }}
                  className="h-7 px-3 rounded border border-border disabled:opacity-40 hover:bg-base">上一页</button>
                <span className="text-secondary">{page + 1} / {pages}(共 {total} 条)</span>
                <button disabled={page + 1 >= pages} onClick={() => { setPage(p => p + 1); setSelected(null) }}
                  className="h-7 px-3 rounded border border-border disabled:opacity-40 hover:bg-base">下一页</button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

/** 紧凑列表行(需求⑧) */
function NewsRow({ n, active, onClick }: { n: NewsItem; active: boolean; onClick: () => void }) {
  return (
    <button onClick={onClick}
      className={`w-full text-left px-3 py-2 transition-colors
                  sm:grid sm:grid-cols-[74px_60px_1fr_86px] sm:gap-2 sm:items-start
                  flex items-start gap-2 ${active ? 'bg-accent/10' : 'hover:bg-base/50'}`}>
      {/* 桌面: 时间/来源独立成列, 与表头对齐; 移动: 隐藏, 由标题下方那行承载 */}
      <span className="hidden sm:block text-[10px] text-secondary font-mono pt-0.5">{n.time?.slice(5, 16)}</span>
      <span className="hidden sm:block text-[10px] text-secondary pt-0.5 truncate">{SOURCE_NAMES[n.source] || n.source}</span>
      <div className="flex-1 min-w-0">
        <div className="text-[13px] text-foreground leading-snug line-clamp-2">{n.title}</div>
        <div className="flex items-center gap-1.5 mt-1">
          {/* 移动端保留"来源 · 时间"标注(那里没有表头) */}
          <span className="text-[10px] text-secondary sm:hidden">{SOURCE_NAMES[n.source] || n.source} · {n.time?.slice(5, 16)}</span>
          {n.codes.length > 0 && <span className="text-[10px] text-accent">{n.names[0] || n.codes[0]}{n.codes.length > 1 ? `+${n.codes.length - 1}` : ''}</span>}
        </div>
      </div>
      <div className="shrink-0 flex flex-col items-end gap-1">
        <SentimentBadge s={n.sentiment} />
        {!n.analyzed && <span className="text-[9px] text-muted">未分析</span>}
      </div>
    </button>
  )
}

/** 右侧详情(需求⑧) */
function NewsDetail({ n }: { n: NewsItem }) {
  return (
    <div className="rounded-card border border-border bg-surface p-4 space-y-3">
      <div className="flex items-center gap-1.5 flex-wrap">
        {n.category && n.category !== '其他' && <span className="rounded px-1.5 py-0.5 text-[10px] bg-accent/10 text-accent">{n.category}</span>}
        <SentimentBadge s={n.sentiment} />
        <span className="text-[10px] text-secondary">{SOURCE_NAMES[n.source] || n.source} · {n.time?.slice(0, 16)}</span>
      </div>
      <div className="text-sm font-medium text-foreground leading-relaxed">{n.title}</div>
      {n.content && n.content !== n.title && (
        <div className="text-xs text-secondary leading-relaxed whitespace-pre-wrap">{n.content}</div>
      )}
      {n.names.length > 0 && (
        <div>
          <div className="text-[11px] text-muted mb-1">关联个股</div>
          <div className="flex flex-wrap gap-1">
            {n.names.map((name, i) => (
              <span key={i} className="rounded bg-accent/10 text-accent px-2 py-0.5 text-[11px]">{name}{n.codes[i] ? ` ${n.codes[i]}` : ''}</span>
            ))}
          </div>
        </div>
      )}
      {n.reason && (
        <div className="rounded bg-base/60 border border-border/60 p-2.5">
          <div className="text-[11px] text-muted mb-0.5">AI 分析</div>
          <div className="text-xs text-foreground/85 leading-relaxed">{n.reason}</div>
        </div>
      )}
      {!n.analyzed && <div className="text-[11px] text-muted">此快讯尚未 AI 分析(点顶部「补跑AI分析」)</div>}
    </div>
  )
}
