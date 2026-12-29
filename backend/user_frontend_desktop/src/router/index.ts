import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

/** 深链由后端下发同一 SPA 入口，桌面端通过 history 路由呈现。 */
export const NAV_ITEMS = [
  { path: '/', name: 'overview', label: '概览', title: '概览' },
  { path: '/positions', name: 'positions', label: '持仓', title: '持仓 · 交割' },
  { path: '/strategy', name: 'strategy', label: '策略', title: '策略跟随' },
  { path: '/market', name: 'market', label: '市场', title: '市场' },
  { path: '/news', name: 'news', label: '新闻', title: '新闻' },
] as const

const routes: RouteRecordRaw[] = [
  { path: '/', name: 'overview', component: () => import('@/views/OverviewView.vue') },
  { path: '/positions', name: 'positions', component: () => import('@/views/PositionsView.vue') },
  { path: '/strategy', name: 'strategy', component: () => import('@/views/StrategyView.vue') },
  { path: '/market', name: 'market', component: () => import('@/views/MarketView.vue') },
  { path: '/news', name: 'news', component: () => import('@/views/NewsView.vue') },
  // 未知路径回概览(桌面 UA 下后端把任意路径都下发成本应用, 这里兜住拼错的深链)
  { path: '/:pathMatch(.*)*', redirect: '/' },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})
