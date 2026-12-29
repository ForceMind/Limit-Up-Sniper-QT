
//
// 原 lib/api.ts 2199 行按域拆进本目录; 调用点的 `import { api } from '@/lib/api'`
// 由 index.ts 聚合导出, 全部零改动。本文件: ApiError + request。
//
// Dev:Vite 代理 /api 到 :3018
// Prod:同源(FastAPI 托管前端 dist)

import { toast } from '@/components/Toast'

const BASE = ''


export class ApiError extends Error {
  readonly status: number
  readonly detail: string
  constructor(status: number, message: string, detail = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const isFormData = init?.body instanceof FormData
  const headers: Record<string, string> = {}
  if (!isFormData) headers['Content-Type'] = 'application/json'

  // 会**整体替换**而不是合并 init.headers —— 调用方传的自定义 header(如鉴权头)
  // 会被这里新建的默认 headers 对象完全覆盖丢失。改成显式合并: 默认值优先级低于
  // 调用方传入值(调用方显式传了 Content-Type 时以调用方为准), FormData 场景仍不设
  // 默认 Content-Type(让浏览器自动带 boundary), 调用方也没传时最终就是空。
  const mergedHeaders = { ...headers, ...(init?.headers as Record<string, string> | undefined) }
  const res = await fetch(`${BASE}${path}`, { ...init, headers: mergedHeaders })
  if (!res.ok) {
    let detail = ''
    try { const j = JSON.parse(await res.text()); detail = j.detail?.reason ?? j.detail ?? j.message ?? '' } catch { /* ignore */ }
    const msg = detail || `${res.status} ${res.statusText}`
    // 401 (未登录/会话过期) 不弹 toast — 由全局认证拦截器统一跳登录页, 避免刷屏
    if (res.status !== 401) toast(msg, 'error')
    throw new ApiError(res.status, msg, detail)
  }
  return res.json() as Promise<T>
}
