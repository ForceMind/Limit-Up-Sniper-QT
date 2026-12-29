import type { Recommendations, Scheduler } from '@/api/types'

/**
 * 「盘中信号」(snapshot.recommendations)列表为空时的那句话 —— 市场页"盘中信号"面板与
 * 概览页"今日复盘"弹层共用(功能对等补齐第6批从 MarketView.vue 原样抽出, 两处不各抄一份)。
 *
 * 按方案 §3.5 分句, 判据只用已有字段, 不编原因:
 *   - 公开快照投影带 requires_login(未登录时后端不下发信号)
 *   - 历史日期视图: 判据是 useDateLookback().isHistoryView(Asia/Shanghai 的"今天"),
 *     不自己拿 new Date().toISOString() 比(浏览器本地时区会与后端认的今天对不上)
 *   - 调度器说休市
 * 调度器块缺失(sched 为空)时不猜是否休市, 落到最后一句。
 */
export function signalEmptyText(
  recs: Recommendations | null | undefined,
  sched: Scheduler | null | undefined,
  isHistoryView: boolean,
): string {
  if (recs?.requires_login) return '登录后查看'
  if (isHistoryView) return '历史日期暂不支持回放'
  if (sched && !sched.market_open) return '非交易时段 · 下个交易日 9:35 起更新'
  return '今日暂无达标信号'
}
