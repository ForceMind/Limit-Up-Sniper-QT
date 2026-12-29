import { useEffect, useRef, useCallback } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { SSE_INVALIDATE_PREFIXES, QK } from './queryKeys'
import { getQueryConfig } from './useQueryConfig'
import { toast } from '@/components/Toast'
import { pushAlertToasts } from '@/components/AlertToast'
import { feedReviewEvent } from './reviewStore'
import type { StrategyAlertEvent } from './api'

/**
 * 全局 SSE hook: 监听后端行情更新推送 + 策略监控通知。
 *
 * - 行情更新 (quotes_updated): 根据 sseRefreshPages 配置过滤 invalidation
 * - 策略监控通知 (strategy_alert): 通过 onAlert 回调弹 toast
 *
 * 应在顶层 Layout 中调用一次。
 */
export function useQuoteStream(
  enabled: boolean,
  sseRefreshPages: Record<string, boolean> | undefined,
  onAlert?: (alerts: StrategyAlertEvent[]) => void,
) {
  const qc = useQueryClient()
  const wsRef = useRef<WebSocket | null>(null)
  const esRef = useRef<EventSource | null>(null)
  // WS 连续"刚连上就断"的次数 —— 用于判定链路不支持 WebSocket 并回退 SSE。
  // 部分代理不转发 WebSocket Upgrade，连接失败时使用 SSE。
  const wsFailRef = useRef(0)
  const fellBackRef = useRef(false)
  const retryRef = useRef<ReturnType<typeof setTimeout>>()
  const pagesRef = useRef(sseRefreshPages)
  pagesRef.current = sseRefreshPages

  const handleAlerts = useCallback((alerts: StrategyAlertEvent[]) => {
    // depth 系统接管通知: 单独处理, 不走 strategy 回调
    const depthAlerts = alerts.filter(a => a.source === 'depth')
    const strategyAlerts = alerts.filter(a => a.source !== 'depth')

    // depth 通知直接 toast(防刷屏: 后端已在状态切换时才推)
    for (const a of depthAlerts.slice(0, 1)) {
      toast(a.message, 'success')
    }

    // 监控告警: 用专用 AlertToast (整批只响一声, 每条都弹, 受 maxVisible 上限保护)
    if (strategyAlerts.length > 0) {
      // 有 onAlert 回调时走回调, 否则弹 AlertToast
      if (onAlert) {
        onAlert(strategyAlerts)
      }
      // 批量弹通知 (去掉了 slice(0,2) 截断, 让每只新命中都弹 toast; 声音整批只响一次)
      pushAlertToasts(strategyAlerts as any)
    }
  }, [onAlert])

  const enabledRef = useRef(enabled)
  enabledRef.current = enabled

  useEffect(() => {
    // SSE 始终连接 — 监控告警不依赖实时行情开关
    // (quotes_updated 行情刷新受 enabled 控制, strategy_alert 始终处理)

    /** 回退通道: 链路不支持 WebSocket 时用原 SSE 端点(服务端仍保留)。 */
    const connectSSE = () => {
      const es = new EventSource('/api/intraday/stream')
      esRef.current = es
      for (const name of ['quotes_updated', 'depth_updated', 'strategy_alert', 'review_progress']) {
        es.addEventListener(name, (e: MessageEvent) => {
          try { handlers[name]?.(e.data ? JSON.parse(e.data) : undefined) } catch { /* 忽略 */ }
        })
      }
      es.onerror = () => {
        es.close()
        esRef.current = null
        retryRef.current = setTimeout(connectSSE, getQueryConfig().sse.reconnectDelay)
      }
    }

    // handlers 提到 connect 外面: WS 与 SSE 共用同一套事件处理
    const handlers: Record<string, (data: any) => void> = {}

    const connect = () => {
      const openedAt = Date.now()

      // 换掉 SSE 的原因不是协议偏好, 而是资源模型: 服务端 SSE 每条连接要开 4 个
      // asyncio.to_thread 阻塞等待, 占满事件循环默认线程池(2核机器仅6个 worker),
      // 与调度 job 抢线程 → 盘后管道/模型运作/新闻补跑一起被拖慢。
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const ws = new WebSocket(`${proto}//${window.location.host}/api/intraday/ws`)
      wsRef.current = ws

      // 服务端统一发 {event, data}; ping 心跳直接忽略
      handlers['quotes_updated'] = () => {
        // 实时行情未开启时不处理行情刷新
        if (!enabledRef.current) return
        // 根据用户配置过滤 invalidation
        const pages = pagesRef.current
        if (pages) {
          // 只 invalidate 开启的页面对应的 prefix
          const activePrefixes = SSE_INVALIDATE_PREFIXES.filter((p) => {
            // 'quote-status' 始终刷新 (全局状态)
            if (p === 'quote-status') return true
            return pages[p] !== false
          })
          qc.invalidateQueries({
            predicate: (query) =>
              activePrefixes.some(
                (prefix) => String(query.queryKey[0]).startsWith(prefix),
              ),
          })
        } else {
          // 无配置时全部刷新 (向后兼容)
          qc.invalidateQueries({
            predicate: (query) =>
              SSE_INVALIDATE_PREFIXES.some(
                (prefix) => String(query.queryKey[0]).startsWith(prefix),
              ),
          })
        }
      }

      handlers['depth_updated'] = () => {
        // 五档修正完成: 刷新连板梯队 + 看板封单数据。
        // 不受实时行情开关限制 — 修正轮询独立于行情轮询, 用户开了修正就想看实时封单。
        qc.invalidateQueries({ queryKey: ['limit-ladder'] })
        qc.invalidateQueries({ queryKey: ['overview-market'] })
      }

      handlers['strategy_alert'] = (data: any) => {
        try {
            const alerts: StrategyAlertEvent[] = data.alerts || []
            if (alerts.length > 0) {
              handleAlerts(alerts)
              // 实时刷新触发记录列表 + 监控中心徽标
              qc.invalidateQueries({ queryKey: ['alerts'] })
              qc.invalidateQueries({ queryKey: ['alerts-total'] })
            }
        } catch {
          // 忽略解析错误
        }
      }

      // 定时复盘流式进度: 后端到点生成时把 meta/delta/done 推来, 喂进 reviewStore
      // 开着复盘页可看到「边生成边显示」, 切走再回来也能看到生成中/已生成
      handlers['review_progress'] = (evt: any) => {
        try {
          feedReviewEvent(evt)
          // done(后端已归档) → 刷新历史列表, 让新报告出现并可查看
          if (evt.type === 'done') {
            qc.invalidateQueries({ queryKey: QK.reviewReports })
          }
        } catch {
          // 忽略解析错误
        }
      }

      ws.onmessage = (e: MessageEvent) => {
        try {
          const msg = JSON.parse(e.data) as { event?: string; data?: unknown }
          if (!msg.event || msg.event === 'ping') return      // 心跳, 忽略
          handlers[msg.event]?.(msg.data)
        } catch {
          // 忽略解析错误
        }
      }

      ws.onclose = () => {
        wsRef.current = null
        // "刚连上就断"(<2s)视为链路不支持 WS; 连续 3 次直接回退 SSE, 不再空转重连。
        // 正常断线(网络抖动/服务重启)通常已连了一段时间, 不会累加计数。
        if (Date.now() - openedAt < 2000) wsFailRef.current += 1
        else wsFailRef.current = 0
        if (wsFailRef.current >= 3 && !fellBackRef.current) {
          fellBackRef.current = true
          console.warn('[quote] WebSocket 连续握手失败, 回退 SSE 通道')
          connectSSE()
          return
        }
        retryRef.current = setTimeout(connect, getQueryConfig().sse.reconnectDelay)
      }
      // onerror 之后浏览器必然再触发 onclose, 故重连只挂 onclose, 避免连开两条
      ws.onerror = () => { try { ws.close() } catch { /* 已关闭 */ } }
    }

    connect()

    return () => {
      clearTimeout(retryRef.current)
      const ws = wsRef.current
      wsRef.current = null
      if (ws) {
        ws.onclose = null      // 卸载时别触发重连
        ws.close()
      }
      const es = esRef.current
      esRef.current = null
      if (es) {
        es.onerror = null
        es.close()
      }
    }
  }, [qc, handleAlerts])
}
