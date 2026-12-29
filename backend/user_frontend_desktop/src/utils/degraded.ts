/**
 * 快照 degraded_blocks(取数失败的块)的读取口径 —— 与 utils/historyNotice.ts 同一思路:
 * 后端在顶层汇总, 前端各处用同一个函数问"这一块是不是取数失败了", 不各自猜。
 * 失败块的值是 null: 这时要显示"取数失败", 不能按"没有"显示(比如交易准备状态为空
 * 时显示"未跟随"、盘中信号为空时显示"今日暂无达标信号")。
 */
import type { DegradedBlock, FrontSnapshot } from '@/api/types'

/** 块名 → 中文名(横幅列举用); 没登记的块原样显示块名, 看得见好过被吞掉 */
export const DEGRADED_BLOCK_LABELS: Record<string, string> = {
  market_sentiment: '市场情绪',
  market_breadth: '大盘宽度',
  recommendations: '盘中信号',
  model_readiness: '交易准备状态',
  jobs: '交易时段',
  logs: '运行日志',
  frontend_profile: '用户设置',
  subscriptions: '订阅',
}

/** 这一块取数失败的原因; 没失败返回空串 */
export function degradedReason(
  snap: Pick<FrontSnapshot, 'degraded_blocks'> | null | undefined,
  block: string,
): string {
  return snap?.degraded_blocks?.find((d) => d.block === block)?.reason ?? ''
}

/** 某个模型内子块(prices / portfolio / live_metrics)取数失败的原因; 没失败返回空串。
 *  portfolio / live_metrics 为 null 本来也可能是"没账户 / 无实盘", 只有这里非空才是失败。 */
export function modelDegradedReason(
  m: { degraded_blocks?: DegradedBlock[] } | null | undefined,
  block: 'prices' | 'portfolio' | 'live_metrics',
): string {
  return m?.degraded_blocks?.find((d) => d.block === block)?.reason ?? ''
}

/** 只取本页关心的那几块(页面不展示的块失败了, 不在这页提示) */
export function degradedAmong(
  snap: Pick<FrontSnapshot, 'degraded_blocks'> | null | undefined,
  blocks: readonly string[],
): DegradedBlock[] {
  return (snap?.degraded_blocks ?? []).filter((d) => blocks.includes(d.block))
}
