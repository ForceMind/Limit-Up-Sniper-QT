import { onMounted } from 'vue'
import { HttpError, apiGet } from '@/api/client'
import { useAsync } from './useAsync'
import { useDateLookback } from './useDate'
import type { NewsResp, StubMark } from '@/api/types'

/** 新闻请求返回 401 时使用公开快照，其他错误由页面显示。 */
export interface NewsBundle {
  feed: NewsResp
  /** true = 这份数据来自 /api/front/public_snapshot(未登录回退), 不是 /api/quant/news */
  fromPublic: boolean
  stub: StubMark | null
}

/**
 * 后端 `_news_payload` 把 limit 夹在 [1,500]; 200 是它自己的默认值。
 * 桌面一屏能容下的远多于移动端的 30/80, 直接按默认值取, 不另发明一个数。
 */
const LIMIT = 200

export function useNews() {
  const dateLookback = useDateLookback()
  const state = useAsync<NewsBundle>(async () => {
    const as_of = dateLookback.asOf.value || undefined
    try {
      const feed = await apiGet<NewsResp>('/api/quant/news', { limit: LIMIT, as_of })
      return { feed, fromPublic: false, stub: feed._stub ?? null }
    } catch (e) {
      if (!(e instanceof HttpError) || e.status !== 401) throw e
      // 只取 news 这一块 —— 公开快照里其余字段本页用不到, 也不该顺手接进来
      const pub = await apiGet<{ news: NewsResp; _stub?: StubMark }>(
        '/api/front/public_snapshot',
        { as_of },
      )
      return { feed: pub.news, fromPublic: true, stub: pub._stub ?? null }
    }
  })
  onMounted(() => void state.load())
  return state
}
