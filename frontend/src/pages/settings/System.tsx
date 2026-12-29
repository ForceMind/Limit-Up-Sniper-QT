/**
 * 系统设置面板 — 全局行为开关。
 *
 * 独立于实时监控, 放置影响整体应用行为的开关项。
 */
import { useState, useCallback, useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Database, Settings2, Trash2, RefreshCw, Bell, Volume2, Info } from 'lucide-react'
import { usePreferences, useVersion } from '@/lib/useSharedQueries'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PageHeader } from '@/components/PageHeader'
import { refreshAlertToastConfig } from '@/components/AlertToast'
import { SOUND_OPTIONS, previewSound } from '@/lib/notificationSound'

export function SettingsSystemPanel() {
  const qc = useQueryClient()
  const { data: prefs } = usePreferences()
  const { data: versionData } = useVersion()
  const [saving, setSaving] = useState(false)

  const screenerAutoRun = prefs?.screener_auto_run ?? true
  const [clearing, setClearing] = useState(false)
  const [toastEnabled, setToastEnabled] = useState(() => {
    try { return localStorage.getItem('alert_toast_enabled') !== '0' } catch { return true }
  })
  const [toastMax, setToastMax] = useState(() => {
    try {
      const v = parseInt(localStorage.getItem('alert_toast_max') || '', 10)
      return v >= 1 && v <= 5 ? v : 3
    } catch { return 3 }
  })
  const [soundEnabled, setSoundEnabled] = useState(() => {
    try { return localStorage.getItem('alert_sound_enabled') !== '0' } catch { return true }
  })
  const [soundType, setSoundType] = useState(() => {
    try { return localStorage.getItem('alert_sound') || 'ding' } catch { return 'ding' }
  })

  const save = useCallback(async (cfg: Record<string, unknown>) => {
    setSaving(true)
    try {
      await api.updateRealtimeMonitorConfig(cfg)
      qc.invalidateQueries({ queryKey: QK.preferences })
    } finally {
      setSaving(false)
    }
  }, [qc])

  // 刷新前端缓存: 清除 react-query 缓存 + 强制重载 (绕过浏览器缓存)
  // 不动 localStorage (用户列配置/策略池等偏好保留), 也不影响后端的本地股票数据
  const handleClearCache = useCallback(() => {
    setClearing(true)
    qc.clear()
    // 加时间戳参数强制浏览器重新下载所有静态资源
    setTimeout(() => {
      window.location.href = window.location.pathname + '?_t=' + Date.now()
    }, 300)
  }, [qc])

  const [sub, setSub] = useState<'admin' | 'data' | 'notify' | 'other'>('admin')
  return (
    <>
      <PageHeader
        title="系统设置"
        subtitle="全局行为开关 · 管理员设置"
      />
      {/* mt-5: 标题栏分割线到这排按钮原来只有 6px, 而按钮到下方卡片有 24px, 上下悬殊 */}
      <div className="flex gap-1.5 mt-5 mb-4 flex-wrap">
        {([['admin','管理员'],['data','数据备份'],['notify','通知'],['other','其他']] as const).map(([k, label]) => (
          <button key={k} onClick={() => setSub(k)}
            className={`h-8 px-3.5 rounded-lg text-xs font-medium ${sub===k?'bg-accent text-white':'bg-surface ring-1 ring-border/40 text-secondary'}`}>{label}</button>
        ))}
      </div>

      <div hidden={sub!=='admin'}>
        <AdminPathCard />
        <AdminAccountCard />
      </div>
      <div hidden={sub!=='data'}><BackupMigrateCard /></div>
      <div hidden={sub!=='notify'}><MailCard /></div>

      <section hidden={sub!=='other'} className="rounded-card border border-border bg-surface p-5 mt-4">
        <div className="flex items-center gap-2 mb-4">
          <Settings2 className="h-4 w-4 text-accent" />
          <h3 className="text-sm font-medium text-foreground">策略页</h3>
        </div>

        <ToggleRow
          label="进入策略页自动运行策略"
          desc="开启后进入策略页自动跑所有策略获取命中数; 关闭则需手动点击"
          checked={screenerAutoRun}
          disabled={saving}
          onChange={(v) => save({ screener_auto_run: v })}
        />
      </section>

      <section hidden={sub!=='notify'} className="rounded-card border border-border bg-surface p-5 mt-4">
        <div className="flex items-center gap-2 mb-4">
          <Bell className="h-4 w-4 text-accent" />
          <h3 className="text-sm font-medium text-foreground">通知弹窗</h3>
        </div>

        <ToggleRow
          label="开启监控通知弹窗"
          desc="收到监控告警时在右下角弹出通知卡片"
          checked={toastEnabled}
          disabled={saving}
          onChange={(v) => {
            localStorage.setItem('alert_toast_enabled', v ? '1' : '0')
            setToastEnabled(v)
            refreshAlertToastConfig()
          }}
        />

        <div className="flex items-center justify-between gap-4 py-2">
          <div className="min-w-0">
            <div className="text-sm text-foreground">最大弹窗个数</div>
            <div className="text-[11px] text-muted truncate">同时显示的通知数量 (1-5), 超出丢弃最旧的</div>
          </div>
          <select
            value={toastMax}
            disabled={!toastEnabled}
            onChange={(e) => {
              const v = Number(e.target.value)
              localStorage.setItem('alert_toast_max', String(v))
              setToastMax(v)
              refreshAlertToastConfig()
            }}
            className="w-16 h-8 px-1.5 rounded-btn border border-border bg-base text-xs text-foreground disabled:opacity-50"
          >
            {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n}</option>)}
          </select>
        </div>

        <ToggleRow
          label="通知声效"
          desc="收到监控告警时播放提示音"
          checked={soundEnabled}
          disabled={!toastEnabled}
          onChange={(v) => {
            localStorage.setItem('alert_sound_enabled', v ? '1' : '0')
            setSoundEnabled(v)
            if (v) previewSound(soundType)
          }}
        />

        <div className="flex items-center justify-between gap-4 py-2">
          <div className="min-w-0 flex items-center gap-1.5">
            <Volume2 className="h-3.5 w-3.5 text-muted" />
            <div>
              <div className="text-sm text-foreground">声效选择</div>
              <div className="text-[11px] text-muted truncate">选择提示音风格</div>
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <select
              value={soundType}
              disabled={!toastEnabled || !soundEnabled}
              onChange={(e) => {
                const v = e.target.value
                localStorage.setItem('alert_sound', v)
                setSoundType(v)
                if (v !== 'none') previewSound(v)
              }}
              className="w-20 h-8 px-1.5 rounded-btn border border-border bg-base text-xs text-foreground disabled:opacity-50"
            >
              {SOUND_OPTIONS.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
            <button
              onClick={() => previewSound(soundType)}
              disabled={!toastEnabled || !soundEnabled || soundType === 'none'}
              className="px-2 h-8 rounded-btn border border-border bg-base text-xs text-secondary hover:text-foreground hover:border-accent/30 disabled:opacity-50 transition-colors cursor-pointer"
            >
              试听
            </button>
          </div>
        </div>
      </section>

      <section hidden={sub!=='other'} className="rounded-card border border-border bg-surface p-5 mt-6">
        <div className="flex items-center gap-2 mb-4">
          <Trash2 className="h-4 w-4 text-accent" />
          <h3 className="text-sm font-medium text-foreground">缓存</h3>
        </div>

        <div className="flex items-center justify-between gap-4 py-2">
          <div className="min-w-0">
            <div className="text-sm text-foreground">刷新前端缓存</div>
            <div className="text-[11px] text-muted truncate">
              清除页面缓存并强制重新加载 (不影响个人配置和本地股票数据)
            </div>
          </div>
          <button
            onClick={handleClearCache}
            disabled={clearing}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-btn text-xs
                       bg-elevated text-secondary hover:text-foreground transition-colors
                       disabled:opacity-50 shrink-0"
          >
            {clearing ? (
              <RefreshCw className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            {clearing ? '清理中…' : '清理并刷新'}
          </button>
        </div>
      </section>

      <section hidden={sub!=='other'} className="rounded-card border border-border bg-surface p-5 mt-6">
        <div className="flex items-center gap-2 mb-4">
          <Info className="h-4 w-4 text-accent" />
          <h3 className="text-sm font-medium text-foreground">关于</h3>
        </div>

        <div className="flex items-center justify-between gap-4 py-2">
          <div className="min-w-0">
            <div className="text-sm text-foreground">版本</div>
            <div className="text-[11px] text-muted truncate">当前安装的应用版本</div>
          </div>
          <span className="font-mono text-xs text-secondary shrink-0">
            {versionData?.version ?? '—'}
          </span>
        </div>

        <PlatformUpdateRow />
      </section>
    </>
  )
}


// ===== ToggleRow =====

function ToggleRow({
  label,
  desc,
  checked,
  disabled,
  onChange,
}: {
  label: string
  desc: string
  checked: boolean
  disabled?: boolean
  onChange: (v: boolean) => void
}) {
  return (
    <div className="flex items-center justify-between gap-4 py-2">
      <div className="min-w-0">
        <div className="text-sm text-foreground">{label}</div>
        <div className="text-[11px] text-muted truncate">{desc}</div>
      </div>
      <button
        onClick={() => onChange(!checked)}
        disabled={disabled}
        className={`relative inline-flex h-5 w-9 items-center rounded-full shrink-0 transition-colors duration-200 disabled:opacity-50 ${
          checked ? 'bg-accent' : 'bg-elevated'
        }`}
      >
        <span
          className={`inline-block h-3.5 w-3.5 rounded-full bg-white shadow-sm transition-transform duration-200 ${
            checked ? 'translate-x-[18px]' : 'translate-x-[3px]'
          }`}
        />
      </button>
    </div>
  )
}

/** 管理员设置 — 后台入口路径(可自定义 + 一键随机, 防扫描) */
function AdminPathCard() {
  const [current, setCurrent] = useState('')
  const [input, setInput] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/settings/admin-path')
      const d = await r.json()
      setCurrent(d.admin_path || 'admin')
    } catch { /* ignore */ }
  }, [])
  useEffect(() => { load() }, [load])   // 网络副作用走 useEffect(勿在 useState 初始化器里跑)

  const save = async (random: boolean) => {
    setBusy(true); setMsg('')
    try {
      const r = await fetch('/api/settings/admin-path', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: input.trim(), random }),
      })
      const d = await r.json()
      if (d.ok) {
        setCurrent(d.admin_path)
        setInput('')
        setMsg(`✅ 已生效, 新后台地址: ${location.origin}/${d.admin_path} —— 旧路径已失效, 请立即收藏(刷新本页后需从新地址进入)`)
      } else {
        setMsg(`❌ ${d.error || '保存失败'}`)
      }
    } catch (e) {
      setMsg(`❌ ${String((e as Error).message)}`)
    } finally { setBusy(false) }
  }

  return (
    <section className="rounded-card border border-border bg-surface p-5">
      <div className="flex items-center gap-2 mb-2">
        <Settings2 className="h-4 w-4 text-accent" />
        <h3 className="text-sm font-medium text-foreground">管理员设置 · 后台入口路径</h3>
      </div>
      <p className="text-xs text-secondary leading-relaxed mb-3">
        当前后台地址:<span className="font-mono text-foreground">/{current || 'admin'}</span>。
        自定义或随机化入口路径可防扫描机器人探测(原产品的随机后台路径设计)。修改立即生效,旧路径失效。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input value={input} onChange={(e) => setInput(e.target.value)}
          placeholder="自定义路径(3-48位小写字母/数字/-)"
          className="h-9 w-64 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs font-mono focus:outline-none focus:ring-2 focus:ring-accent/30" />
        <button onClick={() => save(false)} disabled={busy || !input.trim()}
          className="h-9 px-4 rounded-lg bg-accent text-white text-xs font-semibold disabled:opacity-40">保存</button>
        <button onClick={() => save(true)} disabled={busy}
          className="h-9 px-4 rounded-lg border border-border text-xs hover:bg-base disabled:opacity-40">一键随机生成</button>
      </div>
      {msg && <div className="mt-2 text-xs text-secondary break-all">{msg}</div>}
    </section>
  )
}

/** 管理员账号 — 用户名+密码修改(需当前密码) */
function AdminAccountCard() {
  const [u, setU] = useState('')
  const [np, setNp] = useState('')
  const [cp, setCp] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    fetch('/api/auth/admin-account')
      .then(r => r.ok ? r.json() : null)
      .then(d => { if (alive && d?.username) setU(d.username) })
      .catch(() => { /* 读不到就留空, 由 placeholder 提示, 不谎报 admin */ })
    return () => { alive = false }
  }, [])
  const save = async () => {
    setBusy(true); setMsg('')
    try {
      const r = await fetch('/api/auth/admin-account', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: u.trim(), new_password: np, current_password: cp }),
      })
      const d = await r.json()
      if (r.ok && d.ok) { setU(d.username); setMsg(`✅ 已保存: 用户名 ${d.username}${d.password_changed ? ' · 密码已更新' : ''}(下次登录生效)`); setNp(''); setCp('') }
      else setMsg(`❌ ${d.detail || '保存失败'}`)
    } catch (e) { setMsg(`❌ ${String((e as Error).message)}`) } finally { setBusy(false) }
  }
  return (
    <section className="rounded-card border border-border bg-surface p-5 mt-4">
      <div className="flex items-center gap-2 mb-2">
        <Settings2 className="h-4 w-4 text-accent" />
        <h3 className="text-sm font-medium text-foreground">管理员账号(用户名 + 密码)</h3>
      </div>
      <p className="text-xs text-secondary mb-3">后台登录需要用户名和密码。如需恢复访问，请参阅部署说明。</p>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 max-w-2xl">
        <input value={u} onChange={e => setU(e.target.value)} placeholder="管理员用户名"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={np} onChange={e => setNp(e.target.value)} type="password" placeholder="新密码(留空不改)"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={cp} onChange={e => setCp(e.target.value)} type="password" placeholder="当前密码(必填)"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
      </div>
      <div className="mt-2 flex items-center gap-2">
        <button onClick={save} disabled={busy || !cp || u.trim().length < 2}
          className="h-9 px-4 rounded-lg bg-accent text-white text-xs font-semibold disabled:opacity-40">保存</button>
        {msg && <span className="text-xs text-secondary">{msg}</span>}
      </div>
    </section>
  )
}



function PlatformUpdateRow() {
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const trigger = async () => {
    setBusy(true); setMsg('')
    try {
      const r = await fetch('/api/remote/update', { method: 'POST' })
      const d = await r.json()
      setMsg(r.ok ? '✅ 已触发更新，请在服务器查看进度' : `❌ ${d.detail || '触发失败'}`)
    } catch (e) { setMsg(`❌ ${String((e as Error).message)}`) } finally { setBusy(false) }
  }
  return (
    <div className="flex items-center justify-between gap-4 py-2">
      <div className="min-w-0">
        <div className="text-sm text-foreground">一键更新平台</div>
        <div className="text-[11px] text-muted truncate">{msg || '由服务器配置的更新处理程序执行'}</div>
      </div>
      <button onClick={trigger} disabled={busy}
        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-btn text-xs bg-accent text-white hover:bg-accent/90 disabled:opacity-50 shrink-0">
        <RefreshCw className="h-3.5 w-3.5" />
        {busy ? '触发中…' : '立即更新'}
      </button>
    </div>
  )
}


function BackupMigrateCard() {
  const [srcUrl, setSrcUrl] = useState('')
  const [srcKey, setSrcKey] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const migrate = async () => {
    if (!srcUrl.trim() || !srcKey.trim()) { setMsg('❌ 请填旧服务器地址和密钥'); return }
    setBusy(true); setMsg('')
    try {
      const r = await fetch('/api/remote/migrate_pull', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source_url: srcUrl.trim(), source_key: srcKey.trim() }),
      })
      const d = await r.json()
      setMsg(r.ok ? '✅ 已开始从旧服务器拉取数据(后台执行, 进度见「系统日志」页)' : `❌ ${d.detail || '失败'}`)
    } catch (e) { setMsg(`❌ ${String((e as Error).message)}`) } finally { setBusy(false) }
  }
  return (
    <section className="rounded-card border border-border bg-surface p-5 mt-4">
      <div className="flex items-center gap-2 mb-2">
        <Database className="h-4 w-4 text-accent" />
        <h3 className="text-sm font-medium text-foreground">数据备份与迁移</h3>
      </div>
      <div className="space-y-4">
        <div className="flex items-center justify-between gap-4">
          <div className="min-w-0">
            <div className="text-sm text-foreground">下载全量备份</div>
            <div className="text-[11px] text-muted">打包下载本机全部业务数据(新闻/模型/交割/用户/龙虎榜/AI审计), tar.gz</div>
          </div>
          <a href="/api/remote/backup" download
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-btn text-xs bg-elevated text-secondary hover:text-foreground transition-colors shrink-0">
            <RefreshCw className="h-3.5 w-3.5" /> 下载备份
          </a>
        </div>
        <div className="border-t border-border/50 pt-3">
          <div className="text-sm text-foreground mb-1">从旧服务器迁移数据(换服务器用)</div>
          <div className="text-[11px] text-muted mb-2">在<b>新服务器</b>后台填旧服务器信息, 数据将直接服务器对服务器传输, 无需中转。旧密钥 = 旧服务器 .env 的 REMOTE_API_KEY。</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-w-2xl">
            <input value={srcUrl} onChange={e => setSrcUrl(e.target.value)} placeholder="旧服务器地址 https://your-domain.example.com"
              className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
            <input value={srcKey} onChange={e => setSrcKey(e.target.value)} type="password" placeholder="旧服务器远程密钥"
              className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
          </div>
          <div className="mt-2 flex items-center gap-2">
            <button onClick={migrate} disabled={busy}
              className="h-9 px-4 rounded-lg bg-accent text-white text-xs font-semibold disabled:opacity-40">
              {busy ? '启动中…' : '开始迁移'}
            </button>
            {msg && <span className="text-xs text-secondary">{msg}</span>}
          </div>
        </div>
      </div>
    </section>
  )
}

/** 邮件通知配置 — SMTP + 交割单邮件(迁移自旧平台) */
function MailCard() {
  const [cfg, setCfg] = useState({ smtp_server: '', smtp_port: 465, smtp_user: '', smtp_password: '', mail_to: '', mail_enabled: false })
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    fetch('/api/settings/mail').then(r => r.json()).then(d =>
      setCfg(c => ({ ...c, smtp_server: d.smtp_server || '', smtp_port: d.smtp_port || 465,
        smtp_user: d.smtp_user || '', mail_to: d.mail_to || '', mail_enabled: !!d.mail_enabled }))).catch(() => {})
  }, [])
  const save = async (test: boolean) => {
    setBusy(true); setMsg('')
    try {
      const r = await fetch('/api/settings/mail', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...cfg, test }) })
      const d = await r.json()
      setMsg(d.status === 'ok' ? '✅ 测试邮件已发送, 请查收' : d.saved ? '✅ 已保存' : `❌ ${d.reason || d.detail || '失败'}`)
    } catch (e) { setMsg(`❌ ${String((e as Error).message)}`) } finally { setBusy(false) }
  }
  return (
    <section className="rounded-card border border-border bg-surface p-5 mt-4">
      <div className="flex items-center gap-2 mb-2">
        <Settings2 className="h-4 w-4 text-accent" />
        <h3 className="text-sm font-medium text-foreground">邮件通知(SMTP)</h3>
      </div>
      <p className="text-xs text-secondary mb-3">上架模型产生交割时自动邮件通知(去重)。465端口走SSL, 其他走STARTTLS。</p>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 max-w-3xl">
        <input value={cfg.smtp_server} onChange={e => setCfg({ ...cfg, smtp_server: e.target.value })} placeholder="SMTP服务器 smtp.qq.com"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={cfg.smtp_port} onChange={e => setCfg({ ...cfg, smtp_port: parseInt(e.target.value) || 465 })} placeholder="端口 465"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={cfg.smtp_user} onChange={e => setCfg({ ...cfg, smtp_user: e.target.value })} placeholder="发件邮箱"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={cfg.smtp_password} onChange={e => setCfg({ ...cfg, smtp_password: e.target.value })} type="password" placeholder="SMTP授权码(留空不改)"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <input value={cfg.mail_to} onChange={e => setCfg({ ...cfg, mail_to: e.target.value })} placeholder="收件邮箱(默认同发件)"
          className="h-9 px-2.5 rounded-lg bg-base ring-1 ring-border/30 text-xs" />
        <label className="flex items-center gap-2 text-xs text-foreground">
          <input type="checkbox" checked={cfg.mail_enabled} onChange={e => setCfg({ ...cfg, mail_enabled: e.target.checked })} />
          启用交割单邮件通知
        </label>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <button onClick={() => save(false)} disabled={busy} className="h-9 px-4 rounded-lg bg-accent text-white text-xs font-semibold disabled:opacity-40">保存</button>
        <button onClick={() => save(true)} disabled={busy} className="h-9 px-4 rounded-lg border border-border text-xs disabled:opacity-40">保存并发测试邮件</button>
        {msg && <span className="text-xs text-secondary">{msg}</span>}
      </div>
    </section>
  )
}
