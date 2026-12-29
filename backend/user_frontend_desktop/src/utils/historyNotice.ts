import type { HistoryNotice } from '@/api/types'

/**
 * 某个顶层块在历史日期视图下是否"仍是当前值"(不是所选日期那天的口径)。
 *
 * 判据完全来自后端**这次响应实际给的** history_notice.current_scope_blocks, 不在前端
 * 另写一份块名单 —— 两份清单迟早对不上(后端新增一块回放限制, 前端这份写死的清单不会
 * 自动跟着更新, 就会漏标)。私有快照与公开快照的清单长度不同(公开快照本来就没有
 * trading_account 等私有块), 空快照(未选历史日期)时 history_notice 是 {}, 任何块都
 * 不算"当前值限定" —— 因为压根没有"所选日期"这回事, 显示的就是它本来的口径。
 */
export function isCurrentScopeBlock(
  notice: HistoryNotice | null | undefined,
  block: string,
): boolean {
  return !!notice?.current_scope_blocks?.includes(block)
}
