import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Save, Loader2, Check, Eye, EyeOff, Database, CheckCircle2, Trash2 } from 'lucide-react'
import { useSettings } from '@/lib/useSharedQueries'
import { QK } from '@/lib/queryKeys'

const INPUT_CLS =
  'w-full h-9 px-2.5 rounded-lg bg-base border-0 ring-1 ring-border/30 text-xs font-mono text-foreground placeholder:text-muted/30 focus:outline-none focus:ring-2 focus:ring-accent/30 transition-shadow'

async function post(path: string, body?: unknown, method = 'POST') {
  const res = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) throw new Error((await res.json().catch(() => ({})))?.detail || `HTTP ${res.status}`)
  return res.json()
}

/** 数据源设置 —— 必盈 Biying(涨停狙击手默认数据源)。 */
export function SettingsDataSourcePanel() {
  const qc = useQueryClient()
  const settings = useSettings()
  const s = settings.data as (typeof settings.data & {
    data_provider?: string
    biying_license_masked?: string
    has_biying_license?: boolean
  }) | undefined

  const [license, setLicense] = useState('')
  const [show, setShow] = useState(false)
  const [saved, setSaved] = useState(false)

  const save = useMutation({
    mutationFn: () => post('/api/settings/biying-license', { license: license.trim() }),
    onSuccess: (r) => {
      if (r.ok) {
        setSaved(true)
        setLicense('')
        setTimeout(() => setSaved(false), 2000)
        qc.invalidateQueries({ queryKey: QK.settings })
        qc.invalidateQueries({ queryKey: QK.capabilities })
      }
    },
  })
  const clear = useMutation({
    mutationFn: () => post('/api/settings/biying-license', undefined, 'DELETE'),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: QK.settings })
      qc.invalidateQueries({ queryKey: QK.capabilities })
    },
  })

  const provider = s?.data_provider ?? 'biying'
  const hasLic = !!s?.has_biying_license

  return (
    <div className="max-w-xl space-y-5">
      <div className="flex items-center gap-2.5">
        <div className="rounded-lg bg-accent/10 p-2"><Database className="h-4 w-4 text-accent" /></div>
        <div>
          <h2 className="text-base font-bold text-foreground">数据源</h2>
          <p className="text-xs text-secondary mt-0.5">当前数据源:<span className="font-mono text-foreground">{provider === 'biying' ? '必盈 Biying' : provider}</span></p>
        </div>
      </div>

      <div className="rounded-card border border-border bg-surface p-4 space-y-3">
        <div className="text-sm font-medium text-foreground">必盈 license</div>
        <p className="text-xs text-secondary leading-relaxed">
          必盈是商业行情 API(日K / 分钟K / 股票列表 / 换手率指标),无档位限制,3000 次/分钟。
          license 保存在服务器本地(不入库),保存后立即生效、无需重启。
        </p>

        {hasLic && (
          <div className="flex items-start gap-2 rounded-btn border border-emerald-500/25 bg-emerald-500/8 px-3 py-2 text-xs text-emerald-500">
            <CheckCircle2 className="h-3.5 w-3.5 mt-px shrink-0" />
            <span>已配置 license(<span className="font-mono">{s?.biying_license_masked}</span>),在下方粘贴新值可替换。</span>
          </div>
        )}

        <div className="relative">
          <input
            type={show ? 'text' : 'password'}
            placeholder={hasLic ? '粘贴新 license 替换当前' : '粘贴必盈 license'}
            value={license}
            onChange={(e) => setLicense(e.target.value)}
            className={INPUT_CLS + ' pr-9'}
          />
          <button type="button" onClick={() => setShow(v => !v)} tabIndex={-1}
            className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted hover:text-foreground">
            {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
          </button>
        </div>

        {save.isError && <div className="text-xs text-danger">保存失败:{String((save.error as Error).message)}</div>}

        <div className="flex items-center gap-2">
          <button
            onClick={() => license.trim() && save.mutate()}
            disabled={save.isPending || !license.trim()}
            className="inline-flex items-center gap-1.5 px-4 h-9 rounded-lg bg-accent text-white text-xs font-semibold hover:bg-accent/90 disabled:opacity-40 transition-all">
            {save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : saved ? <Check className="h-3.5 w-3.5" /> : <Save className="h-3.5 w-3.5" />}
            {save.isPending ? '保存中…' : saved ? '已保存' : '保存'}
          </button>
          {hasLic && (
            <button onClick={() => clear.mutate()} disabled={clear.isPending}
              className="inline-flex items-center gap-1.5 px-3 h-9 rounded-lg text-xs text-secondary hover:text-danger transition-colors">
              <Trash2 className="h-3.5 w-3.5" /> 清除
            </button>
          )}
        </div>
      </div>

      <p className="text-[11px] text-secondary leading-relaxed">
        提示:数据源能力(日K/分钟K)由 provider 声明,保存 license 后即可在「数据」页同步行情;
        盘后管道每交易日自动增量同步。
      </p>
    </div>
  )
}
