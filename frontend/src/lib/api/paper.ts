// paper 域(P4-3 拆分自 lib/api.ts, 方法体逐字未动)
import { request } from './core'
import type {
  PaperSnapshot,
} from './types'

export const paperApi = {
  // ===== 模拟盘 =====
  /** 模拟盘账户快照(现金/持仓盈亏/近期买卖) */
  paperAccount: () => request<PaperSnapshot>('/api/paper/account'),
  /** 模拟买入 */
  paperBuy: (code: string, price: number, qty: number, name = '') =>
    request<{ status: string; cash?: number; reason?: string }>('/api/paper/buy', {
      method: 'POST',
      body: JSON.stringify({ code, price, qty, name }),
    }),
  /** 模拟卖出 */
  paperSell: (code: string, price: number, qty: number) =>
    request<{ status: string; cash?: number; reason?: string }>('/api/paper/sell', {
      method: 'POST',
      body: JSON.stringify({ code, price, qty }),
    }),
}
