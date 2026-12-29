import { useState, useEffect, useCallback } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { X, Sparkles, Save, Loader2, ChevronLeft, AlertTriangle, Settings2, FileText, Copy, Check, Terminal, CheckCircle2, Target } from 'lucide-react'
import { api, type AiConfigPreview } from '@/lib/api'
import { adminBase } from '@/lib/adminBase'
import { storage } from '@/lib/storage'
import { cn } from '@/lib/cn'

// ===== 工具函数 =====

function slugId(): string {
  return 'ai_' + Date.now().toString(36)
}

// 配置字段的中文标签(展示用; 未列出的直接显示键名)
const FIELD_LABELS: Record<string, string> = {
  price_min: '最低股价', price_max: '最高股价',
  market_cap_min: '最低总市值', market_cap_max: '最高总市值',
  float_cap_min: '最低流通市值', float_cap_max: '最高流通市值',
  amount_min: '最低成交额', amount_max: '最高成交额',
  turnover_min: '最低换手率', turnover_max: '最高换手率',
  exclude_st: '剔除ST', exclude_new_days: '剔除次新(天)', boards: '板块', enabled: '基础过滤',
  stop_loss: '止损', trailing_stop: '移动止损',
  trailing_take_profit_activate: '移动止盈激活', trailing_take_profit_drawdown: '移动止盈回撤',
  max_hold_days: '最大持有(天)',
}

function fieldLabel(k: string): string {
  return FIELD_LABELS[k] ?? k
}

function fmtVal(v: any): string {
  if (v === true) return '是'
  if (v === false) return '否'
  if (v === null || v === undefined) return '—'
  if (Array.isArray(v)) return v.join('、')
  if (typeof v === 'number' && Math.abs(v) >= 1e7) return (v / 1e8).toFixed(2) + '亿'
  return String(v)
}

// ===== 组件 =====

const CUSTOM_TEMPLATE = `"""策略简短描述"""
import polars as pl

META = {
    "id": "custom_my_strategy",
    "name": "我的策略",
    "description": "策略描述",
    "tags": ["自定义"],
    "basic_filter": {
        "price_min": 3, "price_max": 200,
        "market_cap_min": 10e8, "amount_min": 0.5e8,
        "exclude_st": True, "exclude_new_days": 30,
    },
    "params": [],
    "scoring": {
        "change_pct": 0.5, "vol_ratio_5d": 0.5,
    },
    "order_by": "score",
    "descending": True,
    "limit": 100,
}

ENTRY_SIGNALS = ["signal_n_day_high"]
EXIT_SIGNALS = ["signal_ma20_breakdown"]
STOP_LOSS = -0.05
MAX_HOLD_DAYS = 20
ALERTS = []

def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    return (
        (pl.col("close") > pl.col("ma20"))
        & (pl.col("volume") > pl.col("vol_ma5") * 1.5)
    )
`

interface Props { open: boolean; onClose: () => void; onSavedId?: (id: string) => void | Promise<void>; mode?: 'create' | 'modify' }

export function StrategyBuilderDialog({ open, onClose, onSavedId, mode = 'create' }: Props) {
  const draftStore = mode === 'modify' ? storage.strategyModify : storage.strategyDraft
  const [step, setStep] = useState(1)
  const [tab, setTab] = useState<'ai' | 'custom'>('ai')
  const [customCopied, setCustomCopied] = useState(false)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [rules, setRules] = useState('')
  const [config, setConfig] = useState<Record<string, any> | null>(null)
  const [preview, setPreview] = useState<AiConfigPreview | null>(null)
  const [instruction, setInstruction] = useState('')
  const [strategyId, setStrategyId] = useState('')

  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [refining, setRefining] = useState(false)
  const [saving, setSaving] = useState(false)
  const [aiStatus, setAiStatus] = useState<{ configured: boolean } | null>(null)
  const [checkedAi, setCheckedAi] = useState(false)
  const [loaded, setLoaded] = useState(false)

  // 打开时恢复草稿
  useEffect(() => {
    if (!open) { setLoaded(false); return }
    const d = draftStore.get(null)
    if (d) {
      setStep(d.step ?? 1); setName(d.name ?? ''); setDescription(d.description ?? '')
      setRules(d.rules ?? ''); setConfig(d.config ?? null); setStrategyId(d.strategyId ?? '')
    }
    setLoaded(true)
  }, [open, draftStore])

  // 打开时检查 AI 状态
  useEffect(() => {
    if (!open || checkedAi) return
    api.strategyAiStatus().then(s => { setAiStatus(s); setCheckedAi(true) }).catch(() => setAiStatus({ configured: false }))
  }, [open, checkedAi])

  const persist = useCallback(() => {
    if (!name && !rules && !config) {
      draftStore.set(null)
    } else {
      draftStore.set({ name, description, direction: 'long', rules, config, step, strategyId })
    }
  }, [name, description, rules, config, step, strategyId, draftStore])
  useEffect(() => { if (loaded) persist() }, [loaded, persist])

  const clearDraft = () => {
    setName(''); setDescription(''); setRules(''); setConfig(null); setPreview(null)
    setStep(1); setError(''); setInstruction(''); setStrategyId('')
  }

  const handleClose = () => { if (name || rules || config) persist(); onClose() }

  // Step 1: 生成配置
  const handleGenerate = async () => {
    if (!name.trim() || !rules.trim()) return
    if (!aiStatus?.configured) { setError('AI 未配置，请在设置页面配置 API Key'); return }
    setLoading(true); setError('')
    try {
      if (!strategyId) setStrategyId(slugId())
      const res = await api.strategyAiConfigGenerate(rules.trim())
      setConfig(res.config); setPreview(res)
      if (!description.trim() && res.config?.description) setDescription(String(res.config.description))
      setStep(2)
    } catch (e: any) {
      const msg = String(e?.message ?? '')
      setError(msg.includes('API Key') || msg.includes('api_key') ? 'AI API Key 未配置或无效' : (msg || '生成失败'))
    } finally { setLoading(false) }
  }

  // Step 2: 对话式微调
  const handleRefine = async () => {
    if (!instruction.trim() || !config) return
    setRefining(true); setError('')
    try {
      const res = await api.strategyAiConfigRefine(config, instruction.trim())
      setConfig(res.config); setPreview(res); setInstruction('')
    } catch (e: any) { setError(String(e?.message ?? '微调失败')) }
    finally { setRefining(false) }
  }

  // 保存为新命名实例
  const handleSave = async () => {
    if (!config || !preview) return
    if (!preview.valid) { setError('配置未通过校验，请先微调修正'); return }
    if (preview.dry_run?.ok === false) { setError('干跑闸未通过：' + preview.dry_run.reason); return }
    setSaving(true); setError('')
    try {
      const id = strategyId || slugId()
      const finalName = name.trim() || String(config.name || id)
      const res = await api.strategyAiConfigSave(id, finalName, config)
      await onSavedId?.(res.id)
      clearDraft()
      setTimeout(() => onClose(), 800)
    } catch (e: any) { setError(String(e?.message ?? '保存失败')) }
    finally { setSaving(false) }
  }

  if (!open) return null

  const params = (config?.params && typeof config.params === 'object') ? config.params : {}
  const basicFilter = (config?.basic_filter && typeof config.basic_filter === 'object') ? config.basic_filter : {}
  const scoring = (config?.scoring && typeof config.scoring === 'object') ? config.scoring : {}
  const risk = (config?.risk && typeof config.risk === 'object') ? config.risk : {}
  const scoreSum = Object.values(scoring).reduce((a: number, b: any) => a + (Number(b) || 0), 0) || 1

  return (
    <AnimatePresence>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm"
        onClick={e => { if (e.target === e.currentTarget) handleClose() }}>
        <motion.div initial={{ opacity: 0, scale: 0.95, y: 10 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.95, y: 10 }}
          className="w-[820px] max-h-[88vh] bg-surface/95 backdrop-blur-xl border border-border/50 rounded-2xl shadow-2xl flex flex-col overflow-hidden">

          {/* 标题 */}
          <div className="grid grid-cols-[1fr_auto_1fr] items-center px-5 py-2.5 border-b border-border/50">
            <div className="flex rounded-lg bg-elevated p-0.5 w-fit">
              <button onClick={() => setTab('ai')} className={cn('px-3 py-1 rounded-md text-xs font-medium transition-all cursor-pointer', tab === 'ai' ? 'bg-warning/15 text-warning' : 'text-muted hover:text-foreground')}>
                <Sparkles className="h-3 w-3 inline mr-1" />AI 生成
              </button>
              <button onClick={() => setTab('custom')} className={cn('px-3 py-1 rounded-md text-xs font-medium transition-all cursor-pointer', tab === 'custom' ? 'bg-accent/15 text-accent' : 'text-muted hover:text-foreground')}>
                <FileText className="h-3 w-3 inline mr-1" />自定义编写
              </button>
            </div>
            <span className="text-sm font-semibold text-foreground">{strategyId && step === 2 ? '策略配置' : '创建策略'}</span>
            <div className="flex items-center justify-end gap-2">
              {tab === 'ai' && (
                <div className="flex items-center gap-1">
                  <span className={'w-5 h-5 rounded-full flex items-center justify-center text-[10px] font-bold ' + (step === 1 ? 'bg-warning/20 text-warning' : 'bg-emerald-400/20 text-emerald-400')}>1</span>
                  <span className="text-muted/20 text-[10px]">—</span>
                  <span className={'w-5 h-5 rounded-full flex items-center justify-center text-[10px] font-bold ' + (step === 2 ? 'bg-warning/20 text-warning' : 'bg-border/50 text-muted')}>2</span>
                </div>
              )}
              <button onClick={handleClose} className="p-1.5 rounded-lg hover:bg-elevated"><X className="h-4 w-4 text-muted" /></button>
            </div>
          </div>

          {/* Tab 描述 */}
          <div className="px-5 py-2 border-b border-border/30 bg-elevated/30">
            {tab === 'ai' ? (
              <div className="flex items-center gap-2 text-[11px]">
                <Sparkles className="h-3.5 w-3.5 text-warning shrink-0" />
                <span className="text-warning/80">AI 只挑选平台策略与参数（不写代码）→ 校验+试跑 → 保存。步骤 1 描述需求 → 步骤 2 预览微调</span>
              </div>
            ) : (
              <div className="flex items-center gap-2 text-[11px]">
                <Terminal className="h-3.5 w-3.5 text-accent shrink-0" />
                <span className="text-muted">适合有 Python 基础的开发者，手动编写策略文件进行深度定制和二次开发</span>
              </div>
            )}
          </div>

          {/* 内容 */}
          <div className="flex-1 overflow-y-auto px-5 py-5 space-y-4">
            {tab === 'ai' ? (<>
            {aiStatus && !aiStatus.configured && (
              <div className="rounded-xl border border-warning/30 bg-warning/5 px-4 py-3 flex items-center gap-3">
                <AlertTriangle className="h-4 w-4 text-warning shrink-0" />
                <div className="flex-1 text-xs text-warning/80">AI API Key 未配置，无法生成策略。填写的内容会自动保存。</div>
                <button onClick={() => { persist(); window.location.href = `${adminBase()}/settings?tab=ai` }}
                  className="h-7 px-3 rounded-lg bg-warning/15 border border-warning/30 text-warning text-xs font-medium flex items-center gap-1.5 hover:bg-warning/20 shrink-0">
                  <Settings2 className="h-3 w-3" />去配置
                </button>
              </div>
            )}

            {step === 1 ? (
              <>
                <div className="space-y-2">
                  <input type="text" value={name} onChange={e => setName(e.target.value)} placeholder="策略名称，如：强势反包"
                    className="w-full h-9 px-3 rounded-lg bg-base border-0 ring-1 ring-border/30 text-sm font-medium text-foreground placeholder:text-muted/30 focus:outline-none focus:ring-2 focus:ring-accent/30" />
                  <input type="text" value={description} onChange={e => setDescription(e.target.value)} placeholder="一句话描述（可选，AI 也会补全）"
                    className="w-full h-8 px-3 rounded-lg bg-base border-0 ring-1 ring-border/30 text-sm text-foreground placeholder:text-muted/30 focus:outline-none focus:ring-2 focus:ring-accent/30" />
                </div>
                <div>
                  <span className="text-[10px] text-muted/50 uppercase tracking-wider mb-1.5 block">策略需求</span>
                  <textarea value={rules} onChange={e => setRules(e.target.value)}
                    placeholder="用大白话描述你想选什么样的票，例如：高换手放量拉升、剔除ST、单只不超过5000万成交额、按涨幅和换手打分、止损6%持有3天。AI 会从平台已有的策略与参数里挑选配置。"
                    className="w-full h-28 px-3 py-2 rounded-lg bg-base border-0 ring-1 ring-border/30 text-sm text-foreground placeholder:text-muted/30 resize-none focus:outline-none focus:ring-2 focus:ring-accent/30" />
                </div>
                {error && <div className="text-[11px] text-danger bg-danger/10 border border-danger/20 rounded-lg px-3 py-2">{error}</div>}
                <button onClick={handleGenerate} disabled={loading || !name.trim() || !rules.trim()}
                  className="w-full h-10 rounded-xl bg-gradient-to-r from-amber-500/20 to-amber-500/10 border border-warning/30 text-warning text-sm font-medium flex items-center justify-center gap-2 hover:from-amber-500/30 hover:to-amber-500/20 disabled:opacity-40 transition-all">
                  {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                  {loading ? 'AI 生成中...' : config ? '重新生成' : 'AI 生成配置'}
                </button>
              </>
            ) : (
              <>
                {/* 配置摘要卡片 */}
                <div className="rounded-xl border border-border/30 bg-surface/30 overflow-hidden">
                  <div className="divide-y divide-border/10">
                    <div className="px-4 py-3">
                      <div className="text-[10px] text-muted/50 uppercase tracking-wider mb-1">基座策略</div>
                      <div className="text-sm text-foreground font-medium">{fmtVal(config?.base_id)}</div>
                      {config?.description && <div className="text-[11px] text-muted mt-0.5">{fmtVal(config.description)}</div>}
                    </div>
                    {Object.keys(params).length > 0 && (
                      <div className="px-4 py-3 space-y-1">
                        <div className="text-[10px] text-muted/50 uppercase tracking-wider">策略参数</div>
                        {Object.entries(params).map(([k, v]) => (
                          <div key={k} className="flex items-center gap-2 text-[11px]">
                            <span className="text-secondary w-28 shrink-0 text-right font-mono">{k}</span>
                            <span className="text-foreground font-mono">{fmtVal(v)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {Object.keys(basicFilter).length > 0 && (
                      <div className="px-4 py-3 space-y-1">
                        <div className="text-[10px] text-muted/50 uppercase tracking-wider">选股过滤</div>
                        {Object.entries(basicFilter).map(([k, v]) => (
                          <div key={k} className="flex items-center gap-2 text-[11px]">
                            <span className="text-secondary w-28 shrink-0 text-right">{fieldLabel(k)}</span>
                            <span className="text-foreground font-mono">{fmtVal(v)}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {Object.keys(scoring).length > 0 && (
                      <div className="px-4 py-3 space-y-2">
                        <div className="text-[10px] text-muted/50 uppercase tracking-wider">评分权重</div>
                        {Object.entries(scoring).map(([k, v]) => (
                          <div key={k} className="flex items-center gap-2">
                            <span className="text-[10px] text-muted w-28 shrink-0 text-right font-mono">{k}</span>
                            <div className="flex-1 h-1.5 bg-elevated rounded-full overflow-hidden">
                              <div className="h-full bg-warning/60 rounded-full" style={{ width: Math.min((Number(v) / scoreSum) * 100, 100) + '%' }} />
                            </div>
                            <span className="w-10 text-right text-[10px] font-mono text-muted">{Math.round((Number(v) / scoreSum) * 100)}%</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {(Object.keys(risk).length > 0 || config?.limit != null || config?.order_by) && (
                      <div className="px-4 py-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
                        {config?.limit != null && <span>选股上限: {fmtVal(config.limit)} 只</span>}
                        {config?.order_by && <span>排序: {fmtVal(config.order_by)}</span>}
                        {Object.entries(risk).map(([k, v]) => (
                          <span key={k}>{fieldLabel(k)}: {typeof v === 'number' && Math.abs(Number(v)) < 1 ? (Number(v) * 100).toFixed(1) + '%' : fmtVal(v)}</span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>

                {/* 校验 + 干跑结果 */}
                {preview && (
                  <div className="space-y-2">
                    {preview.valid ? (
                      <div className="flex items-center gap-2 text-[11px] text-emerald-400 bg-emerald-400/5 border border-emerald-400/20 rounded-lg px-3 py-2">
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />校验通过：所有参数合法
                      </div>
                    ) : (
                      <div className="text-[11px] text-danger bg-danger/10 border border-danger/20 rounded-lg px-3 py-2">
                        <div className="flex items-center gap-1.5 font-medium mb-1"><AlertTriangle className="h-3.5 w-3.5" />校验未通过</div>
                        <ul className="list-disc list-inside space-y-0.5 text-danger/80">
                          {preview.errors.map((e, i) => <li key={i}>{e}</li>)}
                        </ul>
                      </div>
                    )}
                    {preview.dry_run?.ok != null && (
                      <div className={cn('flex items-center gap-2 text-[11px] rounded-lg px-3 py-2 border',
                        preview.dry_run.ok ? 'text-accent bg-accent/5 border-accent/20' : 'text-warning bg-warning/5 border-warning/20')}>
                        <Target className="h-3.5 w-3.5 shrink-0" />
                        {preview.dry_run.ok ? `试跑通过：最近交易日选出 ${preview.dry_run.picked} 只` : `试跑未通过：${preview.dry_run.reason}`}
                      </div>
                    )}
                  </div>
                )}

                {error && <div className="text-[11px] text-danger bg-danger/10 border border-danger/20 rounded-lg px-3 py-2">{error}</div>}

                {/* 对话式微调 */}
                <div className="flex gap-2">
                  <input type="text" value={instruction} onChange={e => setInstruction(e.target.value)}
                    onKeyDown={e => e.key === 'Enter' && handleRefine()}
                    placeholder="用一句话微调，如：止损改成-5%、换手率再高一点、选股上限改成30..."
                    className="flex-1 h-9 px-3 rounded-lg bg-base border-0 ring-1 ring-border/30 text-sm text-foreground placeholder:text-muted/30 focus:outline-none focus:ring-2 focus:ring-accent/30" />
                  <button onClick={handleRefine} disabled={refining || !instruction.trim()}
                    className="h-9 px-4 rounded-lg bg-warning/15 border border-warning/30 text-warning text-xs font-medium flex items-center gap-1.5 hover:bg-warning/20 disabled:opacity-40 transition-all">
                    {refining ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                    AI 微调
                  </button>
                </div>
                <p className="text-[10px] text-muted/40">微调仍受平台参数范围约束，改完会重新校验+试跑。确认无误后点「保存策略」。</p>
              </>
            )}
            </>
            ) : (
              /* 自定义编写 —— 可信开发者路径, 手写 .py, 与 AI 生成互不影响 */
              <div className="space-y-4">
                <div className="rounded-xl border border-border/40 bg-elevated/50 p-4 space-y-2.5">
                  <div className="flex items-center gap-2">
                    <Terminal className="h-4 w-4 text-accent" />
                    <span className="text-sm font-medium text-foreground">自定义策略开发方式</span>
                  </div>
                  <div className="space-y-1.5 text-[11px] text-secondary leading-relaxed">
                    <p>在项目目录 <code className="px-1 py-0.5 rounded bg-base text-xs font-mono text-foreground/80">data/strategies/custom/</code> 下创建 <code className="px-1 py-0.5 rounded bg-base text-xs font-mono text-foreground/80">.py</code> 文件。支持两种模式：</p>
                    <div className="space-y-1 pl-1">
                      <div className="flex items-start gap-1.5">
                        <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-accent/60 shrink-0" />
                        <span><strong className="text-foreground/80">模式 A：单日过滤</strong> — <code className="text-[10px] font-mono text-foreground/80">filter(df, params) → pl.Expr</code></span>
                      </div>
                      <div className="flex items-start gap-1.5">
                        <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-warning/60 shrink-0" />
                        <span><strong className="text-foreground/80">模式 B：历史窗口</strong> — <code className="text-[10px] font-mono text-foreground/80">filter_history(df, params) → pl.DataFrame</code> + <code className="text-[10px] font-mono text-foreground/80">LOOKBACK_DAYS</code></span>
                      </div>
                    </div>
                    <p>完整规范见 <span className="text-accent">docs/strategy-guide.md</span></p>
                  </div>
                </div>
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium text-foreground">快速模板</span>
                    <button onClick={() => { navigator.clipboard.writeText(CUSTOM_TEMPLATE); setCustomCopied(true); setTimeout(() => setCustomCopied(false), 2000) }}
                      className={cn('inline-flex items-center gap-1 px-2 py-1 rounded text-[10px] font-medium transition-all cursor-pointer', customCopied ? 'bg-emerald-400/10 text-emerald-400' : 'bg-elevated text-muted hover:text-foreground hover:bg-accent/10')}>
                      {customCopied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                      {customCopied ? '已复制' : '复制模板'}
                    </button>
                  </div>
                  <pre className="rounded-xl border border-border/40 bg-base p-4 text-[10px] leading-relaxed font-mono text-foreground/70 overflow-auto max-h-[400px]">{CUSTOM_TEMPLATE}</pre>
                </div>
              </div>
            )}
          </div>

          {/* 底部 */}
          {tab === 'ai' && (
          <div className="flex items-center justify-between px-5 py-3 border-t border-border/50 bg-surface/50">
            <button onClick={clearDraft} className="text-[10px] text-muted/40 hover:text-danger transition-colors">重新创建</button>
            <div className="flex items-center gap-2">
              {step === 2 && (
                <>
                  <button onClick={() => setStep(1)} className="h-7 px-3 rounded-lg border border-border text-xs text-secondary hover:text-foreground flex items-center gap-1">
                    <ChevronLeft className="h-3 w-3" />上一步
                  </button>
                  <button onClick={handleSave} disabled={saving || refining || !preview?.valid || preview?.dry_run?.ok === false}
                    className="inline-flex items-center gap-1.5 h-7 px-3 rounded-lg bg-accent text-white text-xs font-medium hover:bg-accent/90 disabled:opacity-50 transition-all">
                    <Save className="h-3 w-3" />
                    {saving ? '保存中...' : '保存策略'}
                  </button>
                </>
              )}
            </div>
          </div>
          )}
        </motion.div>
      </motion.div>
    </AnimatePresence>
  )
}
