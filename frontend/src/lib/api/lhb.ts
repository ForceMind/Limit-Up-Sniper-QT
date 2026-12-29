// lhb 域(P4-3 拆分自 lib/api.ts, 方法体逐字未动)
import { request } from './core'
import type {
  LhbItem,
  LhbSeat,
} from './types'

export const lhbApi = {
  // ===== 龙虎榜 =====
  /** 龙虎榜明细 */
  lhb: (opts: { limit?: number; offset?: number; search?: string; trade_date?: string } = {}) => {
    const p = new URLSearchParams()
    if (opts.limit) p.set('limit', String(opts.limit))
    if (opts.offset) p.set('offset', String(opts.offset))
    if (opts.search) p.set('search', opts.search)
    if (opts.trade_date) p.set('trade_date', opts.trade_date)
    return request<{ items: LhbItem[]; total: number; latest_date: string }>(`/api/lhb?${p.toString()}`)
  },
  /** 手动同步最近 N 天龙虎榜 */
  lhbSync: (days = 30) =>
    request<{ status: string; written: number; start: string; end: string }>(
      `/api/lhb/sync?days=${days}`, { method: 'POST' }),
  /** 某股某日龙虎榜席位明细(游资标识) */
  seatProfiles: () =>
    request<{ profiles: { dept: string; tag: string; appearances: number; buy_amount_yi: number; net_yi: number; stocks: number; avg_next_ret: number | null; win_rate: number | null; samples: number }[]; total_depts?: number; note?: string }>('/api/lhb/seat_profiles'),
  lhbSeats: (code: string, trade_date: string) =>
    request<{ code: string; date: string; buy: LhbSeat[]; sell: LhbSeat[] }>(
      `/api/lhb/seats?code=${code}&trade_date=${trade_date}`),
}
