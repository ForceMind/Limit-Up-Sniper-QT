import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

/**
 * 单个模型的持仓 + 建仓日 —— 抽自模型详情页的持仓页签(`pages/models/tabs/Positions.tsx`),
 * 供交易页的单模型筛选态复用, 两处共一份逻辑, 不各写一遍。
 *
 * 建仓日由 `/runtime` 的持仓项并进来(account 接口本身不带 entry_date), 两个查询
 * 独立发; 拿不到就显示「—」+ 原因(entryStatus), 不拿别的日期冒充。
 */
export function useModelPositions(id: string) {
  const acc = useQuery({ queryKey: QK.modelAccount(id), queryFn: () => api.modelAccount(id) })
  const rt = useQuery({
    queryKey: QK.modelRuntimeLite(id),
    queryFn: () => api.modelRuntime(id, { equity_points: 1, decisions: 0 }),
    staleTime: 60_000,
  })
  const rtPositions = rt.data?.positions
  const entryDates = useMemo(() => {
    const m = new Map<string, string>()
    for (const p of rtPositions ?? []) if (p.entry_date) m.set(p.code, p.entry_date)
    return m
  }, [rtPositions])
  const entryStatus: 'loading' | 'ok' | 'error' = rt.isLoading ? 'loading' : rt.isError ? 'error' : 'ok'

  return { account: acc.data, isLoading: acc.isLoading, isError: acc.isError, entryDates, entryStatus }
}
