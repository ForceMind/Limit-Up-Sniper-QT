import { Suspense, useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { ErrorBoundary } from './ErrorBoundary'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { useQuoteStream } from '@/lib/useQuoteStream'
import { ToastContainer } from '@/components/Toast'
import { AlertToastContainer } from '@/components/AlertToast'
import { AiAnalysisHost } from '@/components/financials/AiAnalysisHost'
import { AiReportBubble } from '@/components/financials/AiReportBubble'
import { StockAnalysisHost } from '@/components/stock-analysis/StockAnalysisHost'
import { StockAnalysisBubble } from '@/components/stock-analysis/StockAnalysisBubble'
import {
  useCapabilities,
  usePreferences,
  useQuoteStatus,
  useVersion,
} from '@/lib/useSharedQueries'
import {
  useToggleRealtimeQuotes,
} from '@/lib/useSharedMutations'
import { QK } from '@/lib/queryKeys'
import { tierRank } from '@/lib/capability-labels'
import {
  Star,
  ScanSearch,
  History,
  FileText,
  Settings,
  Database,
  Loader2,
  LayoutDashboard,
  Tags,
  TrendingUp,
  Flame,
  BarChart3,
  Layers3,
  Landmark,
  Cable,
  RadioTower,
  CheckCircle2,
  BookOpenCheck,
  Boxes,
  Newspaper,
  Trophy,
  Sun,
  Moon,
  UsersRound,
  Coins,
} from 'lucide-react'
import { Logo } from './Logo'
import { api, type IndexQuote } from '@/lib/api'
import { cn } from '@/lib/cn'
import { setCurrentTotal as setAlertTotal, useUnreadAlerts } from '@/lib/monitorBadge'

// 品牌色 — 只用于 logo / brand 区域,不影响功能语义色
const BRAND = '#8B5CF6'

const CORE_INDEXES = [
  { symbol: '000001.SH', name: '上证指数' },
  { symbol: '399001.SZ', name: '深证成指' },
  { symbol: '399006.SZ', name: '创业板指' },
  { symbol: '000680.SH', name: '科创综指' },
] as const

type CoreIndex = (typeof CORE_INDEXES)[number]

/** 主题切换 — 默认亮色主题(红白), 可切暗色主题(localStorage 持久); 两态 title 对称 */
function ThemeToggle({ className = '' }: { className?: string }) {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'))
  const toggle = () => {
    const next = !dark
    setDark(next)
    document.documentElement.classList.toggle('dark', next)
    try { localStorage.setItem('qt_theme', next ? 'dark' : 'light') } catch { /* ignore */ }
  }
  return (
    <button
      onClick={toggle}
      title={dark ? '切换到亮色主题' : '切换到暗色主题'}
      className={cn('shrink-0 rounded-md p-1.5 text-secondary hover:text-foreground hover:bg-elevated transition-colors', className)}
    >
      {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
    </button>
  )
}

// 导航分组(需求⑥): 看的(行情/分析) · 用的(交易/研究) · 管理(运营/设置)
const nav = [
  { to: '/',                label: '看板',     icon: LayoutDashboard, group: '行情' },
  { to: '/news',       label: '新闻',   icon: Newspaper, group: '行情' },
  { to: '/limit-ladder', label: '连板梯队', icon: Flame, group: '行情' },
  { to: '/lhb',        label: '龙虎榜', icon: Trophy, group: '行情' },
  { to: '/indices', label: '指数', icon: BarChart3, group: '行情' },
  { to: '/funds', label: '基金交易', icon: Coins, group: '行情' },
  { to: '/stock-analysis',    label: '个股分析', icon: TrendingUp, group: '分析' },
  { to: '/concept-analysis', label: '概念分析', icon: Layers3, group: '分析' },
  { to: '/industry-analysis', label: '行业分析', icon: Landmark, group: '分析' },
  { to: '/financials', label: '财务分析', icon: FileText, group: '分析' },
  { to: '/review',      label: '复盘',   icon: BookOpenCheck, group: '分析' },
  { to: '/models', label: '量化模型', icon: Boxes, group: '交易' },
  { to: '/trading', label: '交易', icon: Cable, group: '交易' },
  { to: '/screener',   label: '策略',   icon: ScanSearch, group: '交易' },
  { to: '/backtest',   label: '回测',   icon: History, group: '交易' },
  { to: '/watchlist',  label: '自选',   icon: Star, group: '交易' },
  { to: '/monitor', label: '监控中心', icon: RadioTower, group: '交易' },
  { to: '/users',  label: '用户管理', icon: UsersRound, group: '管理' },
  { to: '/loop-audit', label: '闭环控制', icon: RadioTower, group: '管理' },
  { to: '/risk-flow', label: '风控流水', icon: Cable, group: '管理' },
  { to: '/decision-lens', label: '决策透视', icon: FileText, group: '管理' },
  { to: '/ai-audit', label: 'AI审计', icon: FileText, group: '管理' },
  { to: '/system-logs', label: '系统日志', icon: Database, group: '管理' },
  { to: '/data',       label: '数据',   icon: Database, group: '管理' },
] as const

function fmtIndexValue(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return Number(v).toFixed(2)
}

function fmtIndexPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}%`
}

function indexPctClass(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return 'text-muted'
  const n = Number(v)
  if (n === 0) return 'text-foreground'
  return n > 0 ? 'text-bull' : 'text-bear'
}

/** 监控中心未读徽标 — 仅在非监控页且有未读时显示。 */
function MonitorBadge({ active }: { active: boolean }) {
  const unread = useUnreadAlerts()
  // 尊重用户设置: 可在菜单设置里关闭数字提示
  const badgeEnabled = (() => {
    try { return localStorage.getItem('monitor_badge_enabled') !== '0' } catch { return true }
  })()
  if (active || unread <= 0 || !badgeEnabled) return null
  return (
    <span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-danger px-1 text-[9px] font-bold text-white animate-pulse">
      {unread > 99 ? '99+' : unread}
    </span>
  )
}

function SidebarIndexQuotes({ rows, items }: { rows: IndexQuote[] | undefined; items: CoreIndex[] }) {
  if (items.length === 0) return null
  const quoteBySymbol = new Map((rows ?? []).map(q => [q.symbol, q]))
  return (
    <div className="mt-2 grid grid-cols-2 gap-1.5">
      {items.map(item => {
        const q = quoteBySymbol.get(item.symbol)
        const value = q?.last_price ?? q?.close
        const pct = q?.change_pct
        return (
          <NavLink
            key={item.symbol}
            to={`/indices?symbol=${encodeURIComponent(item.symbol)}`}
            className="block rounded bg-elevated/60 px-2 py-1.5 transition-colors hover:bg-elevated"
            title={`${item.name} ${item.symbol}`}
          >
            <div className="flex items-center justify-between gap-1">
              <span className="text-[10px] text-secondary">{item.name}</span>
              <span className={`text-[10px] font-mono ${indexPctClass(pct)}`}>{fmtIndexPct(pct)}</span>
            </div>
            <div className="mt-0.5 truncate font-mono text-[10px] text-foreground/80">
              {fmtIndexValue(value)}
            </div>
          </NavLink>
        )
      })}
    </div>
  )
}

// ===== 档位卡片 =====
export function Layout() {
  // ===== 共享 hooks (替代内联 useQuery) =====
  const { data: caps } = useCapabilities()
  const { data: versionData } = useVersion()
  const { data: prefs } = usePreferences()
  // poll=true: 全局唯一开启条件轮询 (非交易时段 60s 兜底, 交易时段靠 SSE)
  const { data: quoteStatus } = useQuoteStatus({ poll: true })
  const { data: analysisMenus } = useQuery({
    queryKey: QK.analysisMenus,
    queryFn: api.analysisMenus,
  })

  // 数据同步状态轮询: 有活跃 job 时「数据」菜单项显示转圈
  const { data: pipelineJobs } = useQuery({
    queryKey: QK.pipelineJobs,
    queryFn: () => api.pipelineJobs(1),
    refetchInterval: (query) => (query.state.data?.active_id ? 2000 : 15000),

    // 告警/任务的即时通知走 WS(后台也活着), 这个轮询只是刷新没人看的 UI ——
    // 挂后台的标签页此前每 10-15s 打一次 2 核单 worker(评审记录的 502 帮凶)。
    refetchOnWindowFocus: true,
  })
  const isDataSyncing = !!pipelineJobs?.active_id

  // 数据同步完成的"瞬时反馈": isDataSyncing 从 true→false 时显示绿色对勾,
  // 闪烁约 3 秒后自动消失。
  const [dataSyncJustDone, setDataSyncJustDone] = useState(false)
  const prevSyncingRef = useRef(false)
  useEffect(() => {
    // 仅在"刚结束"(true→false)且非首次挂载时触发
    if (prevSyncingRef.current && !isDataSyncing) {
      setDataSyncJustDone(true)
      const t = setTimeout(() => setDataSyncJustDone(false), 3000)
      prevSyncingRef.current = isDataSyncing
      return () => clearTimeout(t)
    }
    prevSyncingRef.current = isDataSyncing
  }, [isDataSyncing])

  const qc = useQueryClient()
  const navigate = useNavigate()
  const [drawerOpen, setDrawerOpen] = useState(false)   // 移动端侧栏抽屉
  const version = versionData?.version
  const realtimeEnabled = prefs?.realtime_quotes_enabled ?? false
  const indicesPinned = prefs?.indices_nav_pinned ?? true
  const sidebarIndexSymbols = prefs?.sidebar_index_symbols ?? CORE_INDEXES.map(p => p.symbol)
  const sidebarIndexes = CORE_INDEXES.filter(item => sidebarIndexSymbols.includes(item.symbol))
  // 卡片数据：固定显示时也拉取（即使实时行情关闭）
  const showSidebarQuotes = indicesPinned || realtimeEnabled
  const { data: sidebarIndexQuotes } = useQuery({
    queryKey: [...QK.indexQuotes, 'sidebar', sidebarIndexSymbols.join(',')] as const,
    queryFn: () => api.indexQuotes(sidebarIndexes.map(p => p.symbol)),
    enabled: showSidebarQuotes && sidebarIndexes.length > 0,
    placeholderData: (prev) => prev,
  })

  // SSE: 行情更新时自动刷新相关 queries + 告警通知
  useQuoteStream(realtimeEnabled, prefs?.sse_refresh_pages)

  const toggleQuote = useToggleRealtimeQuotes()
  const isRunning = quoteStatus?.running ?? false
  const isTrading = quoteStatus?.is_trading_hours ?? false
  const tier = tierRank(caps?.label ?? '')
  const isNoneTier = tier < 0
  const isWatchlistMode = tier === 0
  const realtimeModeLabel = isWatchlistMode ? '自选股' : '全市场'

  // 轮询触发记录总数 → 更新监控中心徽标 (每 15 秒)
  const alertsTotalQuery = useQuery({
    queryKey: ['alerts-total'],
    queryFn: () => api.alertsList({ days: 7, limit: 1 }),
    refetchInterval: 15000,

    // 告警/任务的即时通知走 WS(后台也活着), 这个轮询只是刷新没人看的 UI ——
    // 挂后台的标签页此前每 10-15s 打一次 2 核单 worker(评审记录的 502 帮凶)。
    refetchOnWindowFocus: true,
    select: (data) => data.total,
  })
  // 只在拿到真实总数时同步徽标 (避免 data=undefined 时传 0 重置 lastSeen)
  const alertsTotal = alertsTotalQuery.data
  useEffect(() => {
    if (alertsTotal != null) setAlertTotal(alertsTotal)
  }, [alertsTotal])

  // 合并内置页面 + 可见的扩展分析菜单
  const analysisNav = (analysisMenus?.items ?? [])
    .filter(m => m.visible)
    .map(m => ({ to: `/analysis/${m.id}`, label: m.label, icon: m.icon === 'tags' ? Tags : BarChart3 }))

  // 基金交易: 数据源开关(pipeline_pull_etf)默认关 → 页面必然是空列表。
  // 导航跟着开关走, 而不是挂一个点进去什么都没有的入口。
  // 硬删入口会让"开了开关也找不到页面", 故只隐藏、路由保留 —— 打开开关即自动出现。
  const baseNav = prefs?.pipeline_pull_etf ? nav : nav.filter(n => n.to !== '/funds')
  const allNav = [...baseNav, ...analysisNav]
  const savedOrder = prefs?.nav_order ?? []

  const navItems = savedOrder.length > 0
    ? (() => {
        const byTo = new Map(allNav.map(n => [n.to, n]))
        const ordered = savedOrder
          .map(id => byTo.get(id) ?? byTo.get(`/analysis/${id}`))
          .filter(Boolean)
        const seen = new Set(ordered.map(n => n!.to))
        return [...ordered as typeof allNav, ...allNav.filter(n => !seen.has(n.to))]
      })()
    : allNav

  const hiddenIds = new Set(prefs?.nav_hidden ?? [])
  const visibleNavItems = navItems.filter(n => !hiddenIds.has(n.to) && !hiddenIds.has(n.to.replace(/^\/analysis\//, '')))

  const handleToggle = async (enabled: boolean) => {
    // 开启时重新校验档位
    if (enabled) {
      const fresh = await qc.fetchQuery({
        queryKey: QK.capabilities,
        queryFn: api.capabilities,
      })
      const freshTier = tierRank(fresh.label ?? '')
      if (freshTier < 0) return
      if (freshTier === 0 && (prefs?.realtime_watchlist_symbols?.length ?? 0) === 0) {
        navigate('/watchlist')
        return
      }
    }
    await toggleQuote.mutateAsync(enabled)
    // 仅在交易时段立即获取一次行情
    if (enabled && isTrading) {
      api.intradayRefresh().catch(() => {})
    }
  }

  return (
    // app-viewport = 100dvh(见 index.css): h-screen 的 100vh 在手机上比可视区高出

    <div className="app-viewport grid grid-cols-[14rem_1fr] max-md:grid-cols-1 max-md:grid-rows-[auto_1fr] bg-base text-foreground overflow-hidden">
      {/* 移动端顶栏(仅 <768px): 汉堡 + 品牌 */}
      <header className="hidden max-md:flex items-center gap-2.5 px-4 h-12 border-b border-border bg-surface shrink-0">
        {/* 触控目标 44px(手机端 f): 只在 <768px 放大, 图标居中不变 */}
        <button onClick={() => setDrawerOpen(true)} className="inline-flex items-center justify-center p-1.5 -ml-1.5 rounded-md text-secondary hover:text-foreground max-md:h-11 max-md:w-11 max-md:-ml-3" aria-label="菜单">
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2"><path d="M4 6h16M4 12h16M4 18h16"/></svg>
        </button>
        <Logo size={22} />
        <span className="font-mono font-bold text-[13px] text-foreground">涨停狙击手</span>
        <span className="ml-auto"><ThemeToggle className="max-md:inline-flex max-md:h-11 max-md:w-11 max-md:items-center max-md:justify-center max-md:-mr-3.5" /></span>
      </header>
      {drawerOpen && <div className="md:hidden fixed inset-0 z-40 bg-black/40" onClick={() => setDrawerOpen(false)} />}
      <aside className={cn(
        "border-r border-border bg-surface flex flex-col h-full min-h-0 overflow-hidden",
        "max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-50 max-md:w-64 max-md:shadow-2xl max-md:transition-transform",
        drawerOpen ? "max-md:translate-x-0" : "max-md:-translate-x-full",
      )}>
        <div className="px-5 py-5 border-b border-border shrink-0">
          {/* Brand block — 红色涨停 logo + wordmark + 主题切换 */}
          <div className="flex items-center gap-2.5">
            <Logo size={28} className="shrink-0" />
            <div className="font-mono font-bold text-[13px] tracking-[0.06em] text-foreground leading-tight min-w-0 flex-1">
              <div>涨停狙击手</div>
              <div>Limit-Up Sniper</div>
            </div>
            <ThemeToggle />
          </div>

          <div className="mt-2.5 text-[10px] uppercase tracking-[0.22em] text-secondary">
            Quant · Terminal
          </div>

          <div
            className="mt-3 h-px"
            style={{ background: `linear-gradient(90deg, ${BRAND}88, transparent 80%)` }}
          />
          {/* 数据源/AI 配置卡已移除(不常用, 设置页有; 且旧tier判定对必盈显示错误) */}
        </div>

        <nav className="flex-1 min-h-0 overflow-y-auto px-2 py-3 space-y-0.5">
          {visibleNavItems.map(({ to, label, icon: Icon }, _i) => {
            const g = (nav.find(n => n.to === to) as { group?: string } | undefined)?.group
            const prevTo = _i > 0 ? visibleNavItems[_i - 1].to : ''
            const prevG = (nav.find(n => n.to === prevTo) as { group?: string } | undefined)?.group
            const showHeader = g && g !== prevG && savedOrder.length === 0
            return (<div key={to}>
            {showHeader && (
              <div className="px-3 pt-2.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-muted/70">{g}</div>
            )}
            {(
            <NavLink
              key={to}
              to={to}
              onClick={() => setDrawerOpen(false)}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-3 px-3 py-2 rounded-btn text-sm transition-colors duration-150 ease-smooth',
                  isActive
                    ? 'bg-elevated text-foreground font-medium'
                    : 'text-foreground/80 hover:bg-elevated hover:text-foreground',
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className="h-4 w-4 shrink-0" />
                  <span className="flex-1">{label}</span>
                  {/* 数据同步状态: 同步中转圈, 刚完成显示绿色对勾闪烁 3 秒 */}
                  {to === '/data' && isDataSyncing && (
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
                  )}
                  {to === '/data' && !isDataSyncing && dataSyncJustDone && (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-bull animate-pulse" />
                  )}
                  {/* 监控中心徽标: 仅非监控页且有未读时显示 */}
                  {to === '/monitor' && <MonitorBadge active={isActive} />}
                </>
              )}
            </NavLink>
            )}
            </div>)
          })}
        </nav>

        {/* 全局行情开关(自用平台: 无档位宣传, 统一显示开关) */}
        <div className="border-t border-border px-3 py-2.5 shrink-0">
          {(
            /* Starter+ — 开关 + 跳转设置 */
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 min-w-0">
                <span className={`inline-block h-1.5 w-1.5 rounded-full shrink-0 ${
                  realtimeEnabled && isRunning && isTrading
                    ? 'bg-accent animate-pulse'
                    : realtimeEnabled
                      ? 'bg-warning/60'
                      : 'bg-muted'
                }`} />
                <span className="text-xs text-secondary truncate">
                  实时行情 · {realtimeModeLabel}
                </span>
                <button
                  onClick={() => navigate('/settings?tab=monitoring')}
                  className="text-secondary hover:text-foreground transition-colors shrink-0"
                  title="实时监控设置"
                >
                  <Settings className="h-3 w-3" />
                </button>
              </div>
              <button
                onClick={() => handleToggle(!realtimeEnabled)}
                disabled={toggleQuote.isPending}
                className={`relative inline-flex h-4 w-7 items-center rounded-full shrink-0 transition-colors duration-200 ${
                  realtimeEnabled
                    ? 'bg-accent shadow-[0_0_6px_rgba(59,130,246,0.3)]'
                    : 'bg-elevated'
                } ${toggleQuote.isPending ? 'opacity-50' : 'cursor-pointer'}`}
              >
                <span className={`inline-block h-3 w-3 rounded-full bg-white shadow-sm transition-transform duration-200 ${
                  realtimeEnabled ? 'translate-x-[14px]' : 'translate-x-0.5'
                }`} />
              </button>
            </div>
          )}

          {/* 状态提示 */}
          {realtimeEnabled && !isNoneTier && (
            <div className="mt-1.5 text-[10px] leading-snug">
              {isRunning && isTrading ? (
                <span className="text-accent">行情运行中</span>
              ) : realtimeEnabled && !isTrading ? (
                <span className="text-warning/70">非交易时段，将在交易时间自动开启</span>
              ) : null}
            </div>
          )}
          {showSidebarQuotes && !isWatchlistMode && !isNoneTier && (
            <SidebarIndexQuotes rows={sidebarIndexQuotes?.rows} items={sidebarIndexes} />
          )}
        </div>

        <div className="border-t border-border px-2 py-3 space-y-0.5 shrink-0">
          <NavLink
            to="/settings"
            className={({ isActive }) =>
              cn(
                'flex items-center justify-between gap-3 px-3 py-2 rounded-btn text-sm transition-colors duration-150 ease-smooth',
                isActive
                  ? 'bg-elevated text-foreground font-medium'
                  : 'text-foreground/80 hover:bg-elevated hover:text-foreground',
              )
            }
          >
            <span className="flex items-center gap-3">
              <Settings className="h-4 w-4 shrink-0" />
              <span>设置</span>
            </span>
            <span className="font-mono text-[10px] text-muted/50 select-none">
              {version ?? ''}
            </span>
          </NavLink>


        </div>
      </aside>

      <motion.main
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.25, ease: [0.16, 1, 0.3, 1] }}
        className="h-full overflow-auto scrollbar-gutter-stable"
      >
        <ErrorBoundary>
          <Suspense fallback={
            <div className="min-h-[50vh] grid place-items-center text-xs text-muted">加载中…</div>
          }>
            <Outlet />
          </Suspense>
        </ErrorBoundary>
      </motion.main>
      <ToastContainer />
      <AlertToastContainer />
      <AiAnalysisHost />
      <AiReportBubble />
      <StockAnalysisHost />
      <StockAnalysisBubble />
    </div>
  )
}
