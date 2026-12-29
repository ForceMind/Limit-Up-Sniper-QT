import { lazy } from 'react'
import { createBrowserRouter, Navigate } from 'react-router-dom'
import { Layout } from './components/Layout'
import { Onboarding } from './pages/Onboarding'
import { Auth } from './pages/Auth'
import { useSettings } from './lib/useSharedQueries'
import { adminBase } from './lib/adminBase'
import { Logo } from './components/Logo'

// 路由级懒加载(性能批): 页面按需拆包, 首屏不再打包全部 30 页(此前单包 2.47MB)。
// 页面是命名导出 → lazy 需 default, 故映射 named→default。Layout/Onboarding/Auth(入口壳)
// 保持 eager 避免首屏闪烁; 其余按路由动态 import。
const lazyPage = <K extends string>(load: () => Promise<Record<K, React.ComponentType>>, key: K) =>
  lazy(() => load().then((m) => ({ default: m[key] })))

const Watchlist = lazyPage(() => import('./pages/Watchlist'), 'Watchlist')
const Screener = lazyPage(() => import('./pages/Screener'), 'Screener')
const Backtest = lazyPage(() => import('./pages/Backtest'), 'Backtest')
const Financials = lazyPage(() => import('./pages/Financials'), 'Financials')
const Data = lazyPage(() => import('./pages/Data'), 'Data')
const Monitor = lazyPage(() => import('./pages/Monitor'), 'Monitor')
const Trading = lazyPage(() => import('./pages/Trading'), 'Trading')
const Models = lazyPage(() => import('./pages/models/ModelList'), 'Models')
const ModelDetail = lazyPage(() => import('./pages/models/ModelDetail'), 'ModelDetail')
const News = lazyPage(() => import('./pages/News'), 'News')
const LHB = lazyPage(() => import('./pages/LHB'), 'LHB')
const Users = lazyPage(() => import('./pages/Users'), 'Users')
const AIAudit = lazyPage(() => import('./pages/AIAudit'), 'AIAudit')
const SystemLogs = lazyPage(() => import('./pages/SystemLogs'), 'SystemLogs')
const LoopAudit = lazyPage(() => import('./pages/LoopAudit'), 'LoopAudit')
const RiskFlow = lazyPage(() => import('./pages/RiskFlow'), 'RiskFlow')
const DecisionLens = lazyPage(() => import('./pages/DecisionLens'), 'DecisionLens')
const Dashboard = lazyPage(() => import('./pages/Dashboard'), 'Dashboard')
const AnalysisDetail = lazyPage(() => import('./pages/AnalysisDetail'), 'AnalysisDetail')
const ConceptAnalysis = lazyPage(() => import('./pages/ConceptAnalysis'), 'ConceptAnalysis')
const IndustryAnalysis = lazyPage(() => import('./pages/IndustryAnalysis'), 'IndustryAnalysis')
const StockAnalysis = lazyPage(() => import('./pages/StockAnalysis'), 'StockAnalysis')
const Review = lazyPage(() => import('./pages/Review'), 'Review')
const LimitUpLadder = lazyPage(() => import('./pages/LimitUpLadder'), 'LimitUpLadder')
const Branding = lazyPage(() => import('./pages/Branding'), 'Branding')
const Settings = lazyPage(() => import('./pages/Settings'), 'Settings')
const Indices = lazyPage(() => import('./pages/Indices'), 'Indices')
const Funds = lazyPage(() => import('./pages/Funds'), 'Funds')
const Dev = lazyPage(() => import('./pages/Dev'), 'Dev')

// 首次使用守卫 —— 未完成向导则重定向到 /onboarding
// 只挂在根路由上;/onboarding 本身不被守卫,避免循环重定向。
// settings 由 Layout 预取,守卫判定不产生额外请求。
function OnboardingGuard({ children }: { children: React.ReactNode }) {
  const settings = useSettings()

  // 仅首次加载(本地无缓存)时显示占位。
  // 后台重取 (isFetching) 时本地已有上一份缓存可用, 直接放行, 避免切页时整屏 logo 闪烁。
  // 防误重定向已由 Onboarding/AI 等处 invalidate 前的 setQueryData 同步缓存兜底。
  if (settings.isLoading) {
    return (
      <div className="min-h-screen bg-base grid place-items-center">
        <div className="flex flex-col items-center gap-3 text-muted">
          <Logo size={28} className="text-foreground" />
          <div className="text-xs">加载中…</div>
        </div>
      </div>
    )
  }

  // 查询出错或字段缺失时不拦截 —— 宁可放行,也不把用户卡在空白页
  if (settings.data && settings.data.onboarding_completed === false) {
    return <Navigate to="/onboarding" replace />
  }

  return <>{children}</>
}

export const router = createBrowserRouter([
  { path: '/onboarding', element: <Onboarding /> },
  { path: '/login', element: <Auth /> },
  {
    path: '/',
    element: (
      <OnboardingGuard>
        <Layout />
      </OnboardingGuard>
    ),
    children: [
      { index: true, element: <Dashboard /> },
      { path: 'overview', element: <Navigate to="/" replace /> },
      { path: 'analysis', element: <Navigate to="/settings?tab=ext-pages" replace /> },
      { path: 'analysis/:menuId', element: <AnalysisDetail /> },
      { path: 'concept-analysis', element: <ConceptAnalysis /> },
      { path: 'industry-analysis', element: <IndustryAnalysis /> },
      { path: 'stock-analysis', element: <StockAnalysis /> },
      { path: 'review', element: <Review /> },
      { path: 'watchlist', element: <Watchlist /> },
      { path: 'screener', element: <Screener /> },
      { path: 'backtest', element: <Backtest /> },
      { path: 'financials', element: <Financials /> },
      { path: 'data', element: <Data /> },
      { path: 'monitor', element: <Monitor /> },
      { path: 'trading', element: <Trading /> },
      { path: 'models', element: <Models /> },
      { path: 'models/:id', element: <ModelDetail /> },
      { path: 'news', element: <News /> },
      { path: 'lhb', element: <LHB /> },
      { path: 'users', element: <Users /> },
      { path: 'ai-audit', element: <AIAudit /> },
      { path: 'system-logs', element: <SystemLogs /> },
      { path: 'loop-audit', element: <LoopAudit /> },
      { path: 'risk-flow', element: <RiskFlow /> },
      { path: 'decision-lens', element: <DecisionLens /> },
      { path: 'limit-ladder', element: <LimitUpLadder /> },
      { path: 'indices', element: <Indices /> },
      { path: 'funds', element: <Funds /> },
      { path: 'branding', element: <Branding /> },
      { path: 'settings', element: <Settings /> },
      // 隐藏路由：开发者工具（不暴露在菜单，仅供调试）
      { path: 'dev', element: <Dev /> },
      // 旧路由兼容重定向
      { path: 'settings/keys', element: <Navigate to="/settings?tab=account" replace /> },
      { path: 'settings/ai', element: <Navigate to="/settings?tab=ai" replace /> },
      { path: 'settings/queries', element: <Navigate to="/settings?tab=queries" replace /> },
    ],
  },
  // 管理后台 basename 统一走 adminBase() —— 兜底必须与跳转处一致, 否则路径重复(见该文件注释)
], { basename: adminBase() })
