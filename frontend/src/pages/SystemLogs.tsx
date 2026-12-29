import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { QueryState } from '@/components/QueryState'
import { api } from '@/lib/api'

interface LogItem { ts: string; level: string; logger: string; msg: string; category?: string }

const PAGE = 100
const LEVEL_CLS: Record<string, string> = {
  错误: 'text-danger', 警告: 'text-warning', 信息: 'text-secondary', 调试: 'text-muted',
}

export function SystemLogs() {
  const [page, setPage] = useState(0)
  const [level, setLevel] = useState('')
  const [category, setCategory] = useState('')
  const [kw, setKw] = useState('')
  const params = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
  if (level) params.set('level', level)
  if (category) params.set('category', category)
  if (kw) params.set('keyword', kw)
  const q = useQuery({
    queryKey: ['sys-logs', page, level, category, kw],
    queryFn: () => api.systemLogs<{ items: LogItem[]; total: number; capacity: number; categories: string[] }>(params),
    refetchInterval: 5000,
  })
  const d = q.data
  const pages = Math.max(1, Math.ceil((d?.total ?? 0) / PAGE))

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="系统日志" subtitle="运行时日志(内存缓冲, 每5秒刷新)· 免SSH查看" />
      <div className="flex-1 overflow-auto px-5 py-5">
        <div className="max-w-5xl mx-auto space-y-3">
          <div className="flex items-center gap-2">
            <select value={level} onChange={e => { setLevel(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs text-foreground">
              <option value="">全部级别</option>
              <option value="ERROR">错误</option>
              <option value="WARNING">警告</option>
              <option value="INFO">信息</option>
            </select>
            <select value={category} onChange={e => { setCategory(e.target.value); setPage(0) }}
              className="h-9 px-2 rounded-lg bg-surface ring-1 ring-border/40 text-xs text-foreground">
              <option value="">全部分类</option>
              {(d?.categories ?? []).map(c => <option key={c} value={c}>{c}</option>)}
            </select>
            <input value={kw} onChange={e => { setKw(e.target.value); setPage(0) }} placeholder="关键字(消息/模块)"
              className="h-9 px-3 rounded-lg bg-surface ring-1 ring-border/40 text-xs flex-1 min-w-40 text-foreground" />
            <span className="text-xs text-secondary shrink-0">{d ? `${d.total} / ${d.capacity}` : '—'}</span>
          </div>
          <div className="rounded-card border border-border bg-surface overflow-hidden font-mono text-[11px]">
            <QueryState query={q} what="系统日志" isEmpty={x => !x.items.length} empty="没有符合条件的日志">
              {x => x.items.map((l, i) => (
                <div key={i} className="flex gap-2 px-3 py-1 border-t border-border/25 hover:bg-base/40">
                  <span className="text-muted shrink-0">{l.ts.slice(5)}</span>
                  <span className={`shrink-0 w-10 ${LEVEL_CLS[l.level] || 'text-secondary'}`}>{l.level}</span>
                  <span className="text-accent shrink-0 w-20 truncate">{l.category || '系统'}</span>
                  <span className="text-foreground/85 break-all">{l.msg}</span>
                </div>
              ))}
            </QueryState>
          </div>
          <div className="flex items-center justify-center gap-2 text-xs">
            <button disabled={page === 0} onClick={() => setPage(p => p - 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">上一页</button>
            <span className="text-secondary">{page + 1} / {pages}</span>
            <button disabled={page + 1 >= pages} onClick={() => setPage(p => p + 1)} className="h-7 px-3 rounded border border-border disabled:opacity-40">下一页</button>
          </div>
        </div>
      </div>
    </div>
  )
}
