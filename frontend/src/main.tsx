import React from 'react'
import ReactDOM from 'react-dom/client'
import { RouterProvider } from 'react-router-dom'
import { QueryClient, QueryClientProvider, QueryCache } from '@tanstack/react-query'
import { router } from './router'
import { adminBase } from './lib/adminBase'
import { ApiError } from './lib/api'
import './index.css'

// 全局认证拦截: 任何 query/mutation 收到 401 (未登录/会话过期) → 跳登录页。
// api.ts 的 request() 已对 401 静默 (不弹 toast), 这里统一负责跳转。
// 排除 /login 自身的请求, 避免登录页请求失败又跳登录形成死循环。
const _redirectToLogin = (() => {
  let redirecting = false
  return (err: unknown) => {
    if (redirecting) return
    if (!(err instanceof Error)) return
    const msg = err.message || ''
    // 401 (未登录/会话过期) → 跳登录页
    // 403 未初始化 (面板未设密码, 公网访问) → 也跳登录页(显示设密码提示)
    //

    // 原来的 msg.includes('401') 既漏判(后端多条 401 措辞不含这些词, 会话过期后
    // 根本不跳登录)又误判(业务报错文案里带 "401" 就把人踢下线)。文案匹配只作为
    // 非 ApiError 来源(第三方库/手工 throw)的兜底, 且**去掉了 '401' 这个子串**——
    // 它是误判的唯一来源, 而真 401 现在由状态码稳稳兜住。
    const status = err instanceof ApiError ? err.status : 0
    const is401 = status === 401
      || (status === 0 && (msg.includes('未登录') || msg.includes('会话已过期')))
    const isNotInit = msg.includes('尚未初始化访问密码') || msg.includes('NOT_INITIALIZED')
    if (!is401 && !isNotInit) return
    // 管理后台挂在动态 basename(window.__ADMIN_BASE__, 如 /admin 或自定义随机路径),
    // 登录页也在该 base 下。必须带前缀, 否则跳到裸 /login → 分发器当成用户端路径 →
    // 返回 Vue 用户前端(表现为"访问后台变前台", 手机未登录态必现)。
    const loginPath = `${adminBase()}/login`
    // 已在登录页则不跳(避免死循环)
    if (window.location.pathname === loginPath) return
    redirecting = true
    const redirect = encodeURIComponent(window.location.pathname + window.location.search)
    window.location.href = `${loginPath}?redirect=${redirect}`
  }
})()

const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: (err) => _redirectToLogin(err),
  }),
  defaultOptions: {
    queries: {
      staleTime: 5_000,           // 5s 内复用,与 §4.2 Repository 不变量一致
      refetchOnWindowFocus: false,
    },
    mutations: {
      onError: (err) => _redirectToLogin(err),
    },
  },
})

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </React.StrictMode>
)
