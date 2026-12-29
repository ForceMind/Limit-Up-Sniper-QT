import { useMemo, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PageHeader } from '@/components/PageHeader'
import { toast } from '@/components/Toast'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { ResetPasswordDialog } from '@/components/ResetPasswordDialog'
import { KpiTile } from '@/components/models/KpiTile'
import { api } from '@/lib/api'
import { DASH, money, pnlClass, signMoney } from '@/pages/models/shared'

interface UserItem {
  username: string
  nickname: string
  created_at: number
  banned: boolean
  register_ip: string
  last_login_at: number
  last_login_ip: string
  last_login_ua: string
  login_history: { ts: string; ip: string; ua: string }[]
  following_model: string
  followed_at: string
  account: { total_asset: number; cash: number; positions: number; total_pnl: number } | null
}
interface LogItem { ts: string; ip: string; ua: string; method: string; path: string; status: number; username: string }
interface BannedIp { ip: string; reason: string; banned_at: string; until: number }

function fmtTs(t: number): string {
  return t ? new Date(t * 1000).toLocaleString('zh-CN', { hour12: false }) : '—'
}
function isToday(unixSec: number): boolean {
  if (!unixSec) return false
  const d = new Date(unixSec * 1000)
  const now = new Date()
  return d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()
}
/** 粗校验, 不追求 RFC 完整实现 —— 挡住明显打错的输入, 真正的合法性交给后端。 */
function looksLikeIp(s: string): boolean {
  const parts = s.trim().split('.')
  return parts.length === 4 && parts.every(p => /^\d{1,3}$/.test(p) && +p <= 255)
}

const PAGE_SIZE = 50
const DURATIONS: [string, number][] = [['1 小时', 1], ['24 小时', 24], ['7 天', 24 * 7], ['永久', 0]]

type PendingConfirm =
  | { kind: 'ban'; user: UserItem }
  | { kind: 'unban'; user: UserItem }
  | { kind: 'ipUnban'; ip: string }
  | { kind: 'ipBan'; ip: string; reason: string; hours: number }
  | null

export function Users() {
  const qc = useQueryClient()
  const [tab, setTab] = useState<'users' | 'log' | 'banned'>('users')
  const [expand, setExpand] = useState('')
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'banned' | 'following'>('all')
  // 日志分页 + 筛选(不无限下拉, 全站长列表规范)
  const [logPage, setLogPage] = useState(0)
  const [logStatus, setLogStatus] = useState('')
  const [logIp, setLogIp] = useState('')
  const [logPath, setLogPath] = useState('')
  // IP 黑名单: 手动封禁表单
  const [ipInput, setIpInput] = useState('')
  const [ipReason, setIpReason] = useState('')
  const [ipHours, setIpHours] = useState(24)
  const [resetTarget, setResetTarget] = useState<string | null>(null)
  const [resetResult, setResetResult] = useState<{ password?: string; generated?: boolean } | null>(null)
  const [confirm, setConfirm] = useState<PendingConfirm>(null)

  const users = useQuery({ queryKey: ['qtadmin-users'], queryFn: () => api.qtUsers<{ items: UserItem[]; total: number }>() })
  // 跟踪模型只显示原始 model_id 太不友好——拉一次模型列表做 id→name 映射(不新增后端接口)。
  const modelsQ = useQuery({ queryKey: ['models-name-lookup'], queryFn: () => api.models() })
  const modelName = useMemo(() => {
    const m = new Map<string, string>()
    for (const x of modelsQ.data?.models ?? []) m.set(x.id, x.name)
    return m
  }, [modelsQ.data])

  const logQs = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(logPage * PAGE_SIZE) })
  if (logStatus) logQs.set('status', logStatus)
  if (logIp) logQs.set('ip', logIp)
  if (logPath) logQs.set('path_kw', logPath)
  const log = useQuery({
    queryKey: ['qtadmin-log', logPage, logStatus, logIp, logPath],
    queryFn: () => api.accessLog<{ items: LogItem[]; total: number }>(logQs),
    enabled: tab === 'log',
  })
  const logTotal = log.data?.total ?? 0
  const logPages = Math.max(1, Math.ceil(logTotal / PAGE_SIZE))
  const banned = useQuery({ queryKey: ['qtadmin-banned'], queryFn: () => api.bannedIps<{ items: BannedIp[] }>(), enabled: tab === 'banned' })

  const banUser = useMutation({
    mutationFn: (v: { u: string; banned: boolean }) => api.banUser(v.u, v.banned),
    onSuccess: (_r, v) => { toast(v.banned ? '已封禁(登录态已吊销)' : '已解封', 'success'); qc.invalidateQueries({ queryKey: ['qtadmin-users'] }); setConfirm(null) },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const ipUnban = useMutation({
    mutationFn: (ip: string) => api.unbanIp(ip),
    onSuccess: () => { toast('已解封 IP', 'success'); qc.invalidateQueries({ queryKey: ['qtadmin-banned'] }); setConfirm(null) },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const ipBan = useMutation({
    mutationFn: (v: { ip: string; reason: string; hours: number }) => api.banIp(v.ip, v.reason, v.hours),
    onSuccess: () => {
      toast('已封禁 IP', 'success'); qc.invalidateQueries({ queryKey: ['qtadmin-banned'] }); setConfirm(null)
      setIpInput(''); setIpReason(''); setIpHours(24)
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const resetPwd = useMutation({
    mutationFn: (v: { u: string; pw?: string }) =>
      api.resetUserPassword<{ password?: string; generated?: boolean }>(v.u, v.pw),
    onSuccess: (r) => { setResetResult({ password: r.password, generated: r.generated }); qc.invalidateQueries({ queryKey: ['qtadmin-users'] }) },
    onError: (e: Error) => { toast(e.message, 'error'); setResetTarget(null) },
  })

  const usersItems = users.data?.items
  const allUsers = useMemo(() => usersItems ?? [], [usersItems])
  const totalUsers = users.data?.total ?? allUsers.length
  const bannedCount = allUsers.filter(u => u.banned).length
  const followingCount = allUsers.filter(u => u.following_model && !u.banned).length
  const newTodayCount = allUsers.filter(u => isToday(u.created_at)).length

  const filteredUsers = useMemo(() => {
    const kw = search.trim().toLowerCase()
    return allUsers.filter(u => {
      if (statusFilter === 'banned' && !u.banned) return false
      if (statusFilter === 'following' && !(u.following_model && !u.banned)) return false
      if (kw && !`${u.nickname} ${u.username}`.toLowerCase().includes(kw)) return false
      return true
    })
  }, [allUsers, search, statusFilter])

  const submitIpBan = () => {
    const ip = ipInput.trim()
    if (!looksLikeIp(ip)) { toast('IP 格式不对, 应形如 203.0.113.77', 'error'); return }
    if (banned.data?.items.some(b => b.ip === ip)) { toast('该 IP 已在黑名单中', 'error'); return }
    setConfirm({ kind: 'ipBan', ip, reason: ipReason.trim() || '手动封禁(未填原因)', hours: ipHours })
  }

  const dialogProps: {
    title: string; description: React.ReactNode; confirmText: string; danger: boolean
    onConfirm: () => void; pending: boolean
  } | null = confirm && (
    confirm.kind === 'ban'
      ? {
          title: `封禁用户「${confirm.user.nickname || confirm.user.username}」?`,
          description: '封禁后立即吊销该用户当前所有登录会话, 他手上的 token 下一次请求就会 401, 也无法再次登录。'
            + (confirm.user.following_model ? ` 该用户正跟踪「${modelName.get(confirm.user.following_model) ?? confirm.user.following_model}」, 跟随随即停止同步。` : ''),
          confirmText: '确认封禁', danger: true,
          onConfirm: () => banUser.mutate({ u: confirm.user.username, banned: true }), pending: banUser.isPending,
        }
      : confirm.kind === 'unban'
      ? {
          title: `解封用户「${confirm.user.nickname || confirm.user.username}」?`,
          description: '解封后该用户可以重新登录(需要用密码重新登录, 之前的登录会话不会自动恢复)。',
          confirmText: '确认解封', danger: false,
          onConfirm: () => banUser.mutate({ u: confirm.user.username, banned: false }), pending: banUser.isPending,
        }
      : confirm.kind === 'ipUnban'
      ? {
          title: `解封 IP「${confirm.ip}」?`,
          description: '解封后该 IP 可以正常访问。若它确实在扫描/爆破, 反扫描机制会在触发阈值后重新自动封禁。',
          confirmText: '确认解封', danger: false,
          onConfirm: () => ipUnban.mutate(confirm.ip), pending: ipUnban.isPending,
        }
      : {
          title: `封禁 IP「${confirm.ip}」?`,
          description: `原因: ${confirm.reason} · 时长: ${confirm.hours === 0 ? '永久' : DURATIONS.find(([, h]) => h === confirm.hours)?.[0] ?? `${confirm.hours} 小时`}。封禁期间该 IP 的所有请求都会被拒绝。`,
          confirmText: '确认封禁', danger: true,
          onConfirm: () => ipBan.mutate({ ip: confirm.ip, reason: confirm.reason, hours: confirm.hours }), pending: ipBan.isPending,
        }
  )

  return (
    <div className="flex flex-col h-full">
      <PageHeader title="用户管理" subtitle="前端用户 · 收集信息(IP/UA/登录历史)· 跟踪与资产 · 访问日志 · 反扫描封禁" />
      <div className="flex-1 overflow-auto px-5 py-6">
        <div className="max-w-5xl mx-auto space-y-4">
          {/* 合计条 */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <KpiTile label="总用户数" value={users.isLoading ? '…' : users.isError ? '加载失败' : totalUsers} emphasis
              sub="前端注册用户(管理端账号不在此列)" />
            <KpiTile label="已封禁" value={users.isLoading ? '…' : users.isError ? '—' : bannedCount}
              cls={bannedCount > 0 ? 'text-danger' : undefined} sub="登录态已吊销" />
            <KpiTile label="活跃跟随中" value={users.isLoading ? '…' : users.isError ? '—' : followingCount} emphasis
              sub="未封禁 · 有跟踪模型" />
            <KpiTile label="今日新注册" value={users.isLoading ? '…' : users.isError ? '—' : newTodayCount}
              sub={new Date().toLocaleDateString('sv-SE')} />
          </div>

          <div className="flex gap-1.5 flex-wrap">
            {([['users', `用户(${totalUsers})`], ['log', '访问日志'], ['banned', 'IP 黑名单']] as const).map(([k, label]) => (
              <button key={k} onClick={() => setTab(k)}
                className={`h-8 px-3 rounded text-xs ${tab === k ? 'bg-accent text-white' : 'border border-border text-secondary hover:bg-base'}`}>
                {label}
              </button>
            ))}
          </div>

          {tab === 'users' && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex gap-1 rounded-btn bg-elevated p-1">
                  {([['all', `全部(${allUsers.length})`], ['banned', `已封禁(${bannedCount})`], ['following', `跟踪中(${followingCount})`]] as const).map(([k, label]) => (
                    <button key={k} onClick={() => setStatusFilter(k)}
                      className={`h-7 px-2.5 rounded text-xs ${statusFilter === k ? 'bg-surface text-foreground shadow' : 'text-secondary'}`}
                      title={k === 'following' ? '与顶部「活跃跟随中」同一口径(未封禁 · 有跟踪模型)' : undefined}>
                      {label}
                    </button>
                  ))}
                </div>
                <input value={search} onChange={e => setSearch(e.target.value)} type="search" placeholder="搜索昵称 / 用户名"
                  className="h-8 min-w-[10rem] flex-1 rounded border border-border bg-base px-2 text-xs" />
              </div>

              {filteredUsers.map((u) => (
                <div key={u.username} className="rounded-card border border-border bg-surface p-3.5">
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-foreground">{u.nickname || u.username}</span>
                      <span className="text-xs text-secondary">@{u.username}</span>
                      {u.banned && <span className="rounded px-1.5 py-0.5 text-[10px] bg-danger/15 text-danger whitespace-nowrap">已封禁</span>}
                      {u.following_model && (
                        <span className="rounded px-1.5 py-0.5 text-[10px] bg-accent/10 text-accent whitespace-nowrap" title={`model_id: ${u.following_model}`}>
                          跟踪 {modelName.get(u.following_model) ?? u.following_model}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <button onClick={() => setExpand(expand === u.username ? '' : u.username)}
                        className="h-7 px-2.5 rounded border border-border text-xs hover:bg-base">{expand === u.username ? '收起' : '详情'}</button>
                      <button onClick={() => { setResetTarget(u.username); setResetResult(null) }}
                        className="h-7 px-2.5 rounded border border-border text-xs text-secondary hover:bg-base">重置密码</button>
                      <button onClick={() => setConfirm(u.banned ? { kind: 'unban', user: u } : { kind: 'ban', user: u })}
                        className={`h-7 px-2.5 rounded border text-xs ${u.banned ? 'border-border text-secondary hover:bg-base' : 'border-danger/40 text-danger hover:bg-danger/10'}`}>
                        {u.banned ? '解封' : '封禁'}
                      </button>
                    </div>
                  </div>
                  <div className="mt-1.5 text-xs text-secondary flex flex-wrap gap-x-4 gap-y-0.5">
                    <span>注册 {fmtTs(u.created_at)} · IP {u.register_ip || DASH}</span>
                    <span>最近登录 {fmtTs(u.last_login_at)} · IP {u.last_login_ip || DASH}</span>
                    {u.account && (
                      <span>
                        总资产 {money(u.account.total_asset)} · 持仓{u.account.positions}只 ·
                        盈亏 <span className={pnlClass(u.account.total_pnl)}>{signMoney(u.account.total_pnl)}</span>
                      </span>
                    )}
                    {!u.account && u.following_model && <span className="text-warning" title="账户构造或快照失败, 不代表盈亏为 0">账户数据暂不可用</span>}
                  </div>
                  {expand === u.username && (
                    <div className="mt-2 rounded bg-base/60 border border-border/60 p-2.5 text-[11px] text-secondary space-y-1">
                      <div>UA:{u.last_login_ua || DASH}</div>
                      <div className="font-medium text-foreground">登录历史(近{u.login_history.length}次):</div>
                      {u.login_history.slice().reverse().map((h, i) => (
                        <div key={i} className="font-mono">{h.ts} · {h.ip} · {h.ua.slice(0, 80)}</div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              {users.isLoading && <div className="rounded-card border border-border bg-surface p-8 text-center text-sm text-secondary">加载中…</div>}
              {users.data && filteredUsers.length === 0 && (
                <div className="rounded-card border border-border bg-surface p-8 text-center text-sm text-secondary">
                  {allUsers.length === 0 ? '还没有注册用户' : '没有匹配的用户'}
                </div>
              )}
            </div>
          )}

          {tab === 'log' && (
            <div className="space-y-2">
              {/* 筛选栏 */}
              <div className="flex flex-wrap items-center gap-2">
                <select value={logStatus} onChange={(e) => { setLogStatus(e.target.value); setLogPage(0) }}
                  className="h-8 px-2 rounded border border-border bg-surface text-xs">
                  <option value="">全部状态</option>
                  <option value="2xx">2xx 成功</option>
                  <option value="4xx">4xx 客户端错(含探测)</option>
                  <option value="401">401 未授权</option>
                  <option value="404">404 未找到</option>
                  <option value="5xx">5xx 服务端错</option>
                </select>
                <input value={logIp} onChange={(e) => { setLogIp(e.target.value); setLogPage(0) }} placeholder="按 IP 筛选"
                  className="h-8 w-36 px-2 rounded border border-border bg-surface text-xs font-mono" />
                <input value={logPath} onChange={(e) => { setLogPath(e.target.value); setLogPage(0) }} placeholder="路径关键词"
                  className="h-8 w-40 px-2 rounded border border-border bg-surface text-xs font-mono" />
                <span className="text-xs text-secondary ml-auto">共 {logTotal} 条</span>
              </div>
              <div className="rounded-card border border-border bg-surface overflow-hidden overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="text-[10px] text-secondary border-b border-border">
                    <tr><th className="text-left py-2 px-3">时间</th><th className="text-left">IP</th><th className="text-left">用户</th><th className="text-left">请求</th><th className="text-right px-3">状态</th></tr>
                  </thead>
                  <tbody>
                    {(log.data?.items ?? []).map((r, i) => (
                      <tr key={i} className="border-b border-border/40">
                        <td className="py-1.5 px-3 font-mono whitespace-nowrap">{r.ts}</td>
                        <td className="font-mono cursor-pointer hover:text-accent" title="点击按此IP筛选" onClick={() => { setLogIp(r.ip); setLogPage(0) }}>{r.ip}</td>
                        <td>{r.username || DASH}</td>
                        <td className="font-mono truncate max-w-72">{r.method} {r.path}</td>
                        <td className={`text-right px-3 font-mono ${r.status >= 400 ? 'text-danger' : 'text-secondary'}`}>{r.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {/* 分页 */}
              <div className="flex items-center justify-center gap-2 text-xs">
                <button disabled={logPage === 0} onClick={() => setLogPage(p => p - 1)}
                  className="h-7 px-3 rounded border border-border disabled:opacity-40 hover:bg-base">上一页</button>
                <span className="text-secondary">{logPage + 1} / {logPages}</span>
                <button disabled={logPage + 1 >= logPages} onClick={() => setLogPage(p => p + 1)}
                  className="h-7 px-3 rounded border border-border disabled:opacity-40 hover:bg-base">下一页</button>
              </div>
            </div>
          )}

          {tab === 'banned' && (
            <div className="space-y-3">
              {/* 手动封禁 IP —— 后端接口一直都有, 之前管理端没给入口 */}
              <div className="rounded-card border border-border bg-surface p-3.5">
                <div className="text-xs font-semibold text-foreground mb-2">手动封禁 IP</div>
                <div className="flex flex-wrap items-end gap-2">
                  <label className="text-xs text-secondary">IP 地址
                    <input value={ipInput} onChange={e => setIpInput(e.target.value)} placeholder="203.0.113.77"
                      className="block mt-1 h-9 w-36 px-2 rounded border border-border bg-base text-sm font-mono" />
                  </label>
                  <label className="text-xs text-secondary flex-1 min-w-[10rem]">封禁原因
                    <input value={ipReason} onChange={e => setIpReason(e.target.value)} placeholder="例如: 手动确认恶意扫描"
                      className="block mt-1 h-9 w-full px-2 rounded border border-border bg-base text-sm" />
                  </label>
                  <label className="text-xs text-secondary">时长
                    <select value={ipHours} onChange={e => setIpHours(+e.target.value)}
                      className="block mt-1 h-9 rounded border border-border bg-base px-2 text-sm">
                      {DURATIONS.map(([label, h]) => <option key={h} value={h}>{label}</option>)}
                    </select>
                  </label>
                  <button onClick={submitIpBan} disabled={!ipInput.trim()}
                    className="h-9 px-4 rounded bg-danger text-white text-sm disabled:opacity-50">封禁</button>
                </div>
              </div>

              {(banned.data?.items ?? []).map((b) => (
                <div key={b.ip} className="rounded-card border border-border bg-surface p-3 flex items-center justify-between flex-wrap gap-2">
                  <div>
                    <span className="font-mono text-sm text-foreground">{b.ip}</span>
                    <span className="ml-3 text-xs text-secondary">{b.reason} · {b.banned_at}{b.until ? '' : ' · 永久'}</span>
                  </div>
                  <button onClick={() => setConfirm({ kind: 'ipUnban', ip: b.ip })}
                    className="h-7 px-2.5 rounded border border-border text-xs hover:bg-base">解封</button>
                </div>
              ))}
              {banned.isLoading && <div className="rounded-card border border-border bg-surface p-8 text-center text-sm text-secondary">加载中…</div>}
              {banned.data && banned.data.items.length === 0 && (
                <div className="rounded-card border border-border bg-surface p-8 text-center text-sm text-secondary">暂无封禁 IP(同IP 60秒内30次401/404将自动封禁24小时)</div>
              )}
            </div>
          )}

          <p className="max-w-[65em] text-[11px] leading-relaxed text-secondary">
            安全机制: ① 反扫描——同 IP 短窗口大量 401/404(路径探测/密码爆破特征)自动封禁。
            ② 登录失败限流。③ 用户封禁即刻吊销登录态。④ 所有 API 访问留痕(IP/UA/路径/状态), 此页可查。
          </p>
        </div>
      </div>

      <ResetPasswordDialog
        open={resetTarget != null}
        username={resetTarget ?? ''}
        result={resetResult}
        pending={resetPwd.isPending}
        onSubmit={pw => resetPwd.mutate({ u: resetTarget!, pw })}
        onClose={() => { setResetTarget(null); setResetResult(null) }}
      />
      {dialogProps && (
        <ConfirmDialog
          open={confirm != null}
          title={dialogProps.title}
          description={dialogProps.description}
          confirmText={dialogProps.confirmText}
          danger={dialogProps.danger}
          pending={dialogProps.pending}
          onConfirm={dialogProps.onConfirm}
          onCancel={() => setConfirm(null)}
        />
      )}
    </div>
  )
}
