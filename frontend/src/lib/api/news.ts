// news 域(P4-3 拆分自 lib/api.ts, 方法体逐字未动)
import { request } from './core'
import type {
  NewsItem,
} from './types'

export const newsApi = {
  // ===== 新闻驱动 =====
  /** 快讯列表 + 合并 AI 分析 */
  news: (opts: { limit?: number; offset?: number; search?: string; sentiment?: string; source?: string; category?: string; analyzed?: string } = {}) => {
    const p = new URLSearchParams()
    if (opts.limit) p.set('limit', String(opts.limit))
    if (opts.offset) p.set('offset', String(opts.offset))
    if (opts.search) p.set('search', opts.search)
    if (opts.sentiment) p.set('sentiment', opts.sentiment)
    if (opts.source) p.set('source', opts.source)
    if (opts.category) p.set('category', opts.category)
    if (opts.analyzed) p.set('analyzed', opts.analyzed)
    return request<{ items: NewsItem[]; total: number; analyzed: number; today_total?: number; today_analyzed?: number }>(`/api/news?${p.toString()}`)
  },
  /** 批量补跑未分析新闻的AI分析 */
  newsAnalyzePending: (limit = 60) =>
    request<{ status: string; analyzed: number; pending: number; reason?: string }>(
      `/api/news/analyze_pending?limit=${limit}`, { method: 'POST' }),
  /** 股票新闻热度榜 */
  newsHotStocks: (days = 3, limit = 20) =>
    request<{ items: { code: string; name: string; count: number; positive: number; negative: number; neutral: number }[]; days: number }>(
      `/api/news/hot_stocks?days=${days}&limit=${limit}`),
  /** 手动拉取最新快讯 + AI 分析 */
  newsSync: () =>
    request<{ status: string; total_news: number; analyzed: number; ai_enabled: boolean }>(
      '/api/news/sync', { method: 'POST' }),
}
