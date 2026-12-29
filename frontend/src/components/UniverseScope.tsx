import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'

interface Cfg {
  version?: number; updated_at?: string; updated_by?: string
  monitor: { boards: Record<string, boolean>; asset_types: Record<string, boolean> }
  tradable: {
    boards: Record<string, boolean>; whitelist_star_kc50?: boolean
    capital_gates?: { gem_min_capital?: number; star_min_capital?: number }
    intraday_max_float_mktcap?: number
  }
}
interface Resp {
  config: Cfg; counts: { monitor: number; tradable: number; total: number }
  audit: { ts: string; by: string; version: number; widened: string[] }[]
  boards: Record<string, string>; asset_types: Record<string, string>
}


export function UniverseScope() {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<Cfg | null>(null)
  const [msg, setMsg] = useState('')
  const q = useQuery({
    queryKey: ['universe'],
    queryFn: () => api.universe<Resp>(),
  })
  const cfg = draft ?? q.data?.config ?? null
  const dirty = draft !== null

  const toggle = (layer: 'monitor' | 'tradable', key: 'boards' | 'asset_types', k: string) => {
    if (!cfg) return
    const next: Cfg = JSON.parse(JSON.stringify(cfg))
    const grp = (next[layer] as unknown as Record<string, Record<string, boolean>>)[key]
    grp[k] = !grp[k]
    if (layer === 'monitor' && key === 'boards' && !grp[k]) next.tradable.boards[k] = false  // 收窄联动
    setDraft(next)
    setMsg('')
  }

  const save = async (confirm = false) => {
    if (!cfg) return
    try {
      const d = await api.universeSave<{ status?: string; widened?: string[]; version?: number }>(cfg, confirm)
      if (d.status === 'need_confirm') {
        setMsg(`⚠ 放宽范围需确认: ${(d.widened || []).join(', ')} — 再点一次"确认放宽"生效`)
        return
      }
      setMsg(`已保存(v${d.version})`)
      setDraft(null)
      qc.invalidateQueries({ queryKey: ['universe'] })
    } catch (e) {
      setMsg(`保存失败: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  if (!q.data || !cfg) return null
  const { counts, boards, asset_types: assetTypes, audit } = q.data
  const needConfirm = msg.startsWith('⚠')

  return (
    <div className="rounded-card border border-border bg-surface p-4">
      <button onClick={() => setOpen(v => !v)} className="text-xs text-accent">
        标的范围管理 · 监控 {counts.monitor} / 可交易 {counts.tradable}(共 {counts.total}) {open ? '▲' : '▾'}
      </button>
      {open && (
        <div className="mt-3 space-y-3 text-xs">
          <div className="grid md:grid-cols-2 gap-4">
            <div>
              <div className="font-medium mb-1.5">监控范围 <span className="text-secondary">平台看的口径(行情/看板/六榜)</span></div>
              <div className="space-y-1">
                {Object.entries(boards).map(([k, label]) => (
                  <label key={k} className="flex items-center gap-2">
                    <input type="checkbox" checked={!!cfg.monitor.boards[k]}
                      onChange={() => toggle('monitor', 'boards', k)} />{label}
                  </label>
                ))}
                <div className="pt-1 border-t border-border/40 mt-1" />
                {Object.entries(assetTypes).map(([k, label]) => (
                  <label key={k} className="flex items-center gap-2">
                    <input type="checkbox" checked={!!cfg.monitor.asset_types[k]}
                      disabled={k === 'stock'}
                      onChange={() => toggle('monitor', 'asset_types', k)} />{label}
                    {k === 'stock' && <span className="text-muted">(必选)</span>}
                  </label>
                ))}
              </div>
            </div>
            <div>
              <div className="font-medium mb-1.5">可交易范围 <span className="text-secondary">模型买的口径(必须 ⊆ 监控)</span></div>
              <div className="space-y-1">
                {Object.entries(boards).map(([k, label]) => (
                  <label key={k} className={`flex items-center gap-2 ${!cfg.monitor.boards[k] ? 'opacity-40' : ''}`}>
                    <input type="checkbox" checked={!!cfg.tradable.boards[k]}
                      disabled={!cfg.monitor.boards[k]}
                      onChange={() => toggle('tradable', 'boards', k)} />{label}
                  </label>
                ))}
                <label className="flex items-center gap-2 pt-1 border-t border-border/40 mt-1">
                  <input type="checkbox" checked={!!cfg.tradable.whitelist_star_kc50}
                    onChange={() => { const n = JSON.parse(JSON.stringify(cfg)); n.tradable.whitelist_star_kc50 = !n.tradable.whitelist_star_kc50; setDraft(n) }} />
                  科创50成分例外放行
                </label>
                <div className="text-secondary pt-1">
                  资金门槛: 创业板 {(cfg.tradable.capital_gates?.gem_min_capital ?? 0) / 10000}万 ·
                  科创板 {(cfg.tradable.capital_gates?.star_min_capital ?? 0) / 10000}万 ·
                  盘中市值上限 {((cfg.tradable.intraday_max_float_mktcap ?? 0) / 1e8).toFixed(0)}亿
                </div>
              </div>
            </div>
          </div>
          {msg && <div className={needConfirm ? 'text-warning' : 'text-emerald-600'}>{msg}</div>}
          <div className="flex items-center gap-2">
            <button disabled={!dirty} onClick={() => save(needConfirm)}
              className="h-7 px-3 rounded bg-accent text-white disabled:opacity-40">
              {needConfirm ? '确认放宽并保存' : '保存'}
            </button>
            {dirty && <button onClick={() => { setDraft(null); setMsg('') }}
              className="h-7 px-3 rounded border border-border">取消</button>}
            <span className="text-muted ml-auto">
              v{cfg.version ?? 1} · {cfg.updated_at?.slice(0, 16) ?? '默认'} · {cfg.updated_by ?? '系统'}
            </span>
          </div>
          {audit.length > 0 && (
            <div className="pt-2 border-t border-border/40">
              <div className="text-secondary mb-1">最近修改</div>
              {audit.slice(0, 5).map((a, i) => (
                <div key={i} className="flex gap-3 text-[10px] text-muted">
                  <span className="font-mono">{a.ts?.slice(5, 16)}</span>
                  <span>v{a.version}</span><span>{a.by}</span>
                  {a.widened?.length > 0 && <span className="text-warning">放宽 {a.widened.join(',')}</span>}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
