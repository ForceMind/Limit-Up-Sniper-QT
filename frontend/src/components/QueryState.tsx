import type { ReactNode } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import { AlertTriangle, Loader2 } from 'lucide-react'

interface Props<T> {
  query: UseQueryResult<T>
  /** 有数据但按业务算"空"时返回 true */
  isEmpty?: (data: T) => boolean
  empty: ReactNode
  /** 失败文案前缀, 如"风控拒单记录" */
  what: string
  children: (data: T) => ReactNode
}

function errText(e: unknown) {
  return e instanceof Error ? e.message : '未知错误'
}

function fmtTime(ms: number) {
  const d = new Date(ms)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** 失败框: 明确说"没取到", 不是"没有"。供 QueryState 和手写分支共用。 */
export function QueryFailure({ what, error, onRetry }: { what: string; error: unknown; onRetry: () => void }) {
  return (
    <div className="p-6 text-center text-sm">
      <div className="inline-flex items-center gap-1.5 text-danger">
        <AlertTriangle className="h-4 w-4" />{what}读取失败: {errText(error)}
      </div>
      <div className="mt-1 text-xs text-secondary">这不代表没有数据, 只是没取到。</div>
      <button onClick={onRetry}
        className="mt-3 h-8 rounded-btn border border-border px-3 text-xs text-secondary hover:text-foreground cursor-pointer">
        重试
      </button>
    </div>
  )
}

/**
 * 审计类页面的四态: 加载 / 失败 / 空 / 过期。
 * 关键: "取不到"不能显示成"没有"。失败且无数据 → 红色失败框(带重试); 有旧数据但最近一次刷新失败 →
 * 照常显示旧数据, 并在上方标出"数据可能过期"; 只有请求成功且确实为空才显示 empty。
 */
export function QueryState<T>({ query, isEmpty, empty, what, children }: Props<T>) {
  const { data, isError, error, isPending, dataUpdatedAt } = query
  if (isPending && data === undefined) {
    return (
      <div className="flex items-center justify-center gap-2 p-8 text-sm text-secondary">
        <Loader2 className="h-4 w-4 animate-spin" />加载中…
      </div>
    )
  }
  if (data === undefined) {
    return <QueryFailure what={what} error={error} onRetry={() => void query.refetch()} />
  }
  const stale = isError ? (
    <div className="flex items-start gap-1.5 border-b border-warning/40 bg-warning/5 px-3 py-1.5 text-[11px] text-warning">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>最近一次刷新失败({errText(error)}), 下面是 {fmtTime(dataUpdatedAt)} 取到的数据, 可能已过期。</span>
    </div>
  ) : null
  if (isEmpty?.(data)) {
    return <>{stale}<div className="p-10 text-center text-sm text-secondary">{empty}</div></>
  }
  return <>{stale}{children(data)}</>
}
