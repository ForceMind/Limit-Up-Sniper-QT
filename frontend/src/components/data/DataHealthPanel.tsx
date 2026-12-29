import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, XCircle, HelpCircle, Loader2 } from 'lucide-react'
import { api, type DataHealth, type DataHealthStatus, type OpsNotifyStatus } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'

const META: Record<DataHealthStatus, { label: string; color: string; border: string; Icon: typeof CheckCircle2 }> = {
  ok:          { label: '正常',   color: 'text-bear'   , border: 'border-border',      Icon: CheckCircle2 },
  degraded:    { label: '有缺口', color: 'text-warning', border: 'border-warning/40',  Icon: AlertTriangle },
  stale:       { label: '已过期', color: 'text-danger',  border: 'border-danger/40',   Icon: XCircle },
  unavailable: { label: '不可用', color: 'text-danger',  border: 'border-danger/40',   Icon: HelpCircle },
}

export function useDataHealth() {
  return useQuery<DataHealth>({
    queryKey: QK.dataHealth,
    queryFn: api.dataHealth,
    refetchInterval: 60_000,
    staleTime: 30_000,
  })
}

/** 数据管理页: 各数据集的日期 / 状态 / 原因。体检由后端每 10 分钟自动跑一次, 状态变化才写应用内告警。 */
export function DataHealthPanel() {
  const q = useDataHealth()
  if (q.isLoading) {
    return <div className="flex items-center gap-2 text-xs text-muted"><Loader2 className="h-3.5 w-3.5 animate-spin" />数据体检中…</div>
  }
  if (q.isError || !q.data) {
    return (
      <div className="rounded-card border border-danger/40 bg-danger/5 px-3 py-2 text-xs text-danger">
        数据体检接口读取失败: {q.error instanceof Error ? q.error.message : '未知错误'}。这本身就说明数据状态未知, 不要当作正常。
      </div>
    )
  }
  const { overall, items, checked_at, notifier } = q.data
  const m = META[overall]
  return (
    <div className={cn('rounded-card border bg-elevated/40 p-3', m.border)}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-sm font-medium">
        <m.Icon className={cn('h-4 w-4', m.color)} />
        <span>数据健康</span>
        <span className={cn('text-xs', m.color)}>{m.label}</span>
        <span className="ml-auto text-[10px] font-normal text-muted">体检于 {checked_at.replace('T', ' ')}</span>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {items.map(it => {
          const im = META[it.status]
          return (
            <div key={it.key} className={cn('rounded-btn border bg-base/40 px-3 py-2', im.border)}>
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <im.Icon className={cn('h-3.5 w-3.5 shrink-0', im.color)} />
                <span className="truncate">{it.label}</span>
                <span className={cn('ml-auto shrink-0 text-[10px]', im.color)}>{im.label}</span>
              </div>
              <div className="mt-1 font-mono text-[11px] text-secondary">
                数据日 {it.as_of ? it.as_of.slice(0, 10) : '—'}
              </div>
              {it.reason && <div className="mt-1 text-[11px] leading-relaxed text-secondary">{it.reason}</div>}
            </div>
          )
        })}
      </div>
      <NotifierLine n={notifier} />
    </div>
  )
}

function fmtTs(ts: number) {
  const d = new Date(ts * 1000)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 外发告警通道状态: 如实说明有没有配、最近一次有没有送达, 不把"没发出去"显示成正常。 */
function NotifierLine({ n }: { n?: OpsNotifyStatus }) {
  let text: string
  let bad = false
  if (!n) {
    text = '外发告警状态未知(后端未返回)'
    bad = true
  } else if (n.configured === null) {
    text = `外发告警状态读取失败: ${n.error ?? '未知错误'}`
    bad = true
  } else if (!n.configured) {
    text = '外发告警: 未配置飞书 Webhook, 异常只在页面显示, 不会推送到手机。到「设置」填写后生效'
    bad = true
  } else if (n.last?.result === 'failed') {
    text = `外发告警: 已配置, 但 ${fmtTs(n.last.ts)} 的一次发送失败(${n.last.title})`
    bad = true
  } else if (n.last) {
    text = `外发告警: 已配置, 最近一次 ${fmtTs(n.last.ts)} 已送达(${n.last.title})`
  } else {
    text = '外发告警: 已配置, 尚无需要外发的异常'
  }
  return <div className={cn('mt-2 text-[11px] leading-relaxed', bad ? 'text-warning' : 'text-muted')}>{text}</div>
}

/** 看板顶部提示条: 只在不正常时出现, 正常时不占位; 体检接口自身读不到时静默(不制造噪音)。 */
export function DataHealthBanner() {
  const q = useDataHealth()
  const bad = q.data?.items.filter(i => i.status !== 'ok') ?? []
  if (!q.data || q.data.overall === 'ok' || bad.length === 0) return null
  const severe = q.data.overall !== 'degraded'
  return (
    <div className={cn('mb-3 flex items-start gap-2 rounded-card border px-3 py-2 text-[11px] leading-relaxed',
      severe ? 'border-danger/40 bg-danger/5' : 'border-warning/40 bg-warning/5')}>
      <AlertTriangle className={cn('mt-0.5 h-3.5 w-3.5 shrink-0', severe ? 'text-danger' : 'text-warning')} />
      <div className="min-w-0 flex-1 text-secondary">
        <strong className="text-foreground">数据异常, 下方部分数字可能不是最新或不完整:</strong>
        <ul className="mt-1 space-y-0.5">
          {bad.map(i => (
            <li key={i.key}><span className="font-medium text-foreground">{i.label}</span>: {i.reason || META[i.status].label}</li>
          ))}
        </ul>
      </div>
    </div>
  )
}
