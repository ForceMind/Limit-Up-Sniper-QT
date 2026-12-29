/**
 * 决策页签: 决策日历(阶段1 迁入) + 决策统计与最近决策(阶段2 接 `/runtime`)。
 *
 * 统计用纯 CSS 横条而不是 ECharts 饼图 —— 详情页已经挂了两张 ECharts, 为三个数字
 * 再拉一个图表类型不划算, 而且横条比饼图更容易读出"拒绝占了多少"。
 *
 * ⚠️ 决策码与 skip 原因**原样保留在悬停里**: 界面显示中文译名(铁律8 用户可见文案
 * 一律中文), 但内部码是排查时的唯一线索, 不能翻译完就丢掉。
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { DecisionCalendar } from '@/components/models/DecisionCalendar'
import { DASH } from '../shared'

/** 决策结论译名。未知码原样显示 —— 不认识就说不认识, 别猜。 */
const DECISION_CN: Record<string, string> = {
  bought: '买入', rejected: '拒绝', stale: '过期',
  hold: '持有不动', sold: '卖出', alert: '预警',
}
const DECISION_CLS: Record<string, string> = {
  bought: 'bg-bull', rejected: 'bg-muted', stale: 'bg-warning',
  hold: 'bg-accent', sold: 'bg-bear', alert: 'bg-warning',
}
/** 后端 skip_reasons 混着中文与几个旧英文码, 这里只翻译后者 */
const SKIP_CN: Record<string, string> = {
  factor_filter: '因子过滤(旧码)',
  board_permission: '板块权限(旧码)',
}
/** 最近决策默认只铺前这么多条; 更多的点「展开全部」—— 页面内不再套一层 max-h 滚动
 *  (可视 384px 装 1300px 内容, 外层页面还在滚, 两层滚动条互相抢滚轮)。 */
const RECENT_FOLD = 20
/** 决策审计接线三态 */
const AUDIT_CN: Record<string, string> = {
  has_decisions: '有决策记录',
  wired_no_decisions: '已接审计但窗口内无记录',
  not_wired: '该执行路径不写决策审计',
  unknown: '接线状态未知',
}

export function DecisionsTab({ id, m }: { id: string; m: QuantModel }) {
  const engine = String((m.genome.params as Record<string, unknown>)?.engine || '')
  // decisions: 200 —— 与 Performance.tsx 共用同一个查询键, 两处参数必须一致, 否则先落地的
  // 那份(只有 20 条)会被复用, 「展开全部」永远出不来。后端上限 500。
  const rt = useQuery({ queryKey: QK.modelRuntime(id), queryFn: () => api.modelRuntime(id, { equity_points: 400, decisions: 200 }) })
  const d = rt.data?.decisions
  const [showAllRecent, setShowAllRecent] = useState(false)
  const recentAll = d?.recent ?? []
  const recent = showAllRecent ? recentAll : recentAll.slice(0, RECENT_FOLD)

  const byDecision = Object.entries(d?.by_decision ?? {}).sort((a, b) => b[1] - a[1])
  const total = byDecision.reduce((s, [, n]) => s + n, 0)
  const skips = Object.entries(d?.skip_reasons ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 10)
  const skipMax = skips[0]?.[1] ?? 1

  return (
    <div className="space-y-4">
      <section className="rounded-card border border-border bg-surface p-4">
        <DecisionCalendar id={id} engine={engine} />
      </section>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">决策统计</h3>
          {d && (
            <>
              <span className="text-[11px] text-secondary">
                窗口内共 {d.total} 条决策审计 · 执行路径 <span className="font-mono">{d.exec_path || DASH}</span>
              </span>
              <span className="ml-auto rounded border border-border px-1.5 py-0.5 text-[10px] text-secondary"
                title={`audit_status=${d.audit_status}; 写入方 ${d.audit_writer || '未知'}`}>
                {AUDIT_CN[d.audit_status] || d.audit_status}
              </span>
            </>
          )}
        </div>
        <div className="p-4">
          {rt.isLoading ? <div className="py-6 text-center text-xs text-secondary">加载中…</div>
          : rt.isError ? <div className="py-6 text-center text-xs text-danger">决策数据加载失败, 不代表没有记录 —— 刷新重试</div>
          : !d || total === 0 ? (
            <div className="py-6 text-center text-xs text-secondary">
              窗口内没有决策审计记录
              {d?.audit_status ? ` —— ${AUDIT_CN[d.audit_status] || d.audit_status}` : ''}
            </div>
          ) : (
            <div className="space-y-4">
              {/* 决策构成: 一条堆叠横条 + 图例 */}
              <div>
                <div className="flex h-5 w-full overflow-hidden rounded">
                  {byDecision.map(([k, n]) => (
                    <div key={k} className={`${DECISION_CLS[k] || 'bg-border'} h-full`}
                      style={{ width: `${(n / total) * 100}%` }}
                      title={`${DECISION_CN[k] || k}(${k}) ${n} 条 · ${((n / total) * 100).toFixed(1)}%`} />
                  ))}
                </div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
                  {byDecision.map(([k, n]) => (
                    <span key={k} className="flex items-center gap-1.5" title={`内部码 ${k}`}>
                      <i className={`inline-block h-2.5 w-2.5 rounded-sm ${DECISION_CLS[k] || 'bg-border'}`} />
                      <span className="text-foreground">{DECISION_CN[k] || k}</span>
                      <span className="font-mono text-secondary">{n}</span>
                      <span className="text-[10px] text-muted">{((n / total) * 100).toFixed(1)}%</span>
                    </span>
                  ))}
                </div>
              </div>

              {/* 未执行原因排行 */}
              <div>
                <div className="mb-1.5 text-xs font-medium text-foreground">
                  未执行原因排行
                  <span className="ml-2 font-normal text-[11px] text-secondary">
                    信号扫到了但没买的理由, 前 {skips.length} 条
                  </span>
                </div>
                {skips.length === 0 ? <div className="text-xs text-secondary">窗口内没有未执行记录</div> : (
                  <div className="space-y-1">
                    {skips.map(([k, n]) => (
                      <div key={k} className="flex items-center gap-2 text-xs">
                        <span className="min-w-0 flex-1 truncate text-secondary" title={k}>{SKIP_CN[k] || k}</span>
                        <span className="h-1.5 rounded bg-accent/40" style={{ width: `${(n / skipMax) * 40}%` }} />
                        <span className="w-10 text-right font-mono text-secondary">{n}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="rounded-card border border-border bg-surface">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border px-4 py-2.5">
          <h3 className="text-sm font-semibold text-foreground">最近决策</h3>
          <span className="text-[11px] text-secondary">决策审计原文, 按时间倒序 · 因子值与阈值并排</span>
        </div>
        <div className="p-3">
          {rt.isLoading ? <div className="py-6 text-center text-xs text-secondary">加载中…</div>
          : rt.isError ? <div className="py-6 text-center text-xs text-danger">决策数据加载失败, 不代表没有记录 —— 刷新重试</div>
          : !recentAll.length ? <div className="py-6 text-center text-xs text-secondary">没有决策记录</div>
          : (
            <ul className="space-y-1.5">
              {recent.map((r, i) => (
                <li key={r.id || i} className="border-b border-border/30 pb-1.5 text-xs last:border-0">
                  <div className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-mono text-[11px] text-secondary">{(r.ts || '').slice(5, 16).replace('T', ' ')}</span>
                    <span className="font-medium text-foreground">{r.name || r.code}</span>
                    <span className="font-mono text-[11px] text-secondary">{r.code}</span>
                    <span className={`rounded px-1.5 text-[10px] ${r.decision === 'bought' ? 'bg-bull/15 text-bull' : 'text-secondary'}`}
                      title={`内部码 ${r.decision}`}>{DECISION_CN[r.decision] || r.decision}</span>
                    {r.rank != null && <span className="text-[10px] text-muted">排名 {r.rank}</span>}
                    {r.score != null && (
                      <span className="font-mono text-[10px] text-muted">
                        分 {r.score.toFixed(3)}{r.threshold != null ? ` / 阈 ${r.threshold.toFixed(3)}` : ''}
                      </span>
                    )}
                  </div>
                  {r.reason && <div className="mt-0.5 text-[11px] text-secondary">{r.reason}</div>}
                  {r.features && Object.keys(r.features).length > 0 && (
                    <div className="mt-0.5 flex flex-wrap gap-x-3 text-[10px] text-muted">
                      {Object.entries(r.features).slice(0, 6).map(([k, v]) => {
                        const th = r.thresholds?.[k]
                        return (
                          <span key={k} className="font-mono">
                            {k} {typeof v === 'number' ? v.toFixed(3) : String(v)}
                            {th != null && <span className="text-secondary"> / 阈 {th.toFixed(3)}</span>}
                          </span>
                        )
                      })}
                    </div>
                  )}
                  {r.sig_title && <div className="mt-0.5 truncate text-[10px] text-muted" title={r.sig_title}>信号: {r.sig_title}</div>}
                </li>
              ))}
            </ul>
          )}
          {recentAll.length > RECENT_FOLD && (
            <button type="button" onClick={() => setShowAllRecent(v => !v)}
              className="mt-2 h-8 w-full rounded border border-border text-xs text-secondary hover:bg-base">
              {showAllRecent ? `收起(只看前 ${RECENT_FOLD} 条)` : `展开全部(${recentAll.length} 条)`}
            </button>
          )}
        </div>
      </section>
    </div>
  )
}
