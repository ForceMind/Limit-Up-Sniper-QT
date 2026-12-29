import { useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { motion, AnimatePresence } from 'framer-motion'
import { useState } from 'react'
import {
  Loader2,
  CheckCircle2,
  ArrowRight,
  ArrowLeft,
  Sparkles,
  Newspaper,
  Trophy,
  Boxes,
  Flame,
  ScanSearch,
  Cable,
  ShieldCheck,
  Database,
} from 'lucide-react'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Logo } from '@/components/Logo'

// ===== 引导页:2 步向导(涨停狙击手)=====
// 0. 欢迎(产品支柱介绍)  1. 完成 → 写标记 → 进面板
// 数据源(必盈)与 AI(DeepSeek)在部署 .env 或「设置」页配置, 引导页不再要 key。

const STEPS = ['欢迎', '完成'] as const
const BRAND = '#8B5CF6'

const HIGHLIGHTS = [
  { icon: Newspaper,   title: '新闻驱动',   desc: '财联社/东财快讯 + DeepSeek 结构化分析涉及个股与情绪', tint: 'text-accent' },
  { icon: Flame,       title: '连板梯队',   desc: '涨停梯队、封板强度、缩量连板等打板因子', tint: 'text-warning' },
  { icon: Trophy,      title: '龙虎榜',     desc: '游资席位净买入,横截面资金博弈信号', tint: 'text-bear' },
  { icon: Boxes,       title: '量化模型',   desc: '策略基因 + 遗传进化训练 + DSR/PBO 反过拟合', tint: 'text-accent' },
  { icon: ScanSearch,  title: '选股回测',   desc: '向量化选股 + T+1/成本/滑点真实回测', tint: 'text-bull' },
  { icon: Cable,       title: '模拟盘',     desc: 'A股 T+1 + 真实成本, 买卖持仓盈亏直呈前端', tint: 'text-warning' },
]

export function Onboarding() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [step, setStep] = useState(0)

  const complete = useMutation({
    mutationFn: api.completeOnboarding,
    onSuccess: (data) => {
      qc.setQueryData(QK.settings, (old: any) =>
        old ? { ...old, onboarding_completed: data.onboarding_completed } : old,
      )
      qc.invalidateQueries({ queryKey: QK.settings })
      navigate('/', { replace: true })
    },
    onError: () => navigate('/', { replace: true }),
  })

  const finish = () => complete.mutate()

  return (
    <div className="relative min-h-screen bg-base overflow-hidden flex flex-col">
      <div className="pointer-events-none absolute inset-0 overflow-hidden">
        <div className="absolute -top-40 -left-40 h-[28rem] w-[28rem] rounded-full blur-[120px] opacity-20"
          style={{ background: `radial-gradient(circle, ${BRAND}, transparent 70%)` }} />
        <div className="absolute -bottom-40 -right-32 h-[26rem] w-[26rem] rounded-full blur-[120px] opacity-15"
          style={{ background: 'radial-gradient(circle, hsl(var(--accent)), transparent 70%)' }} />
      </div>

      <header className="relative z-10 flex items-center justify-between px-6 py-4 border-b border-border">
        <div className="flex items-center gap-2.5 text-foreground">
          <Logo size={24} className="shrink-0" style={{ color: BRAND, filter: `drop-shadow(0 0 8px ${BRAND}55)` }} />
          <span className="text-sm font-semibold tracking-tight">涨停狙击手</span>
        </div>
        <div className="flex items-center gap-1.5">
          {STEPS.map((label, i) => (
            <div key={label} className="flex items-center gap-1.5">
              {i > 0 && <div className="h-px w-3 bg-border" />}
              <motion.div
                animate={{ width: i === step ? 64 : 24,
                  backgroundColor: i === step ? 'hsl(var(--accent))' : i < step ? 'hsl(var(--accent) / 0.6)' : 'hsl(var(--border))' }}
                transition={{ duration: 0.3, ease: [0.16, 1, 0.3, 1] }}
                className="h-1.5 rounded-full" />
            </div>
          ))}
        </div>
        <div className="w-[88px] text-right">
          <span className="text-xs text-muted tabular">{step + 1} / {STEPS.length}</span>
        </div>
      </header>

      <main className="relative z-10 flex-1 flex items-center justify-center px-6 py-10">
        <div className="w-full max-w-xl">
          <AnimatePresence mode="wait">
            <motion.div key={step}
              initial={{ opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -24 }}
              transition={{ duration: 0.25, ease: [0.16, 1, 0.3, 1] }}>
              {step === 0 && <WelcomeStep onNext={() => setStep(1)} onSkip={finish} />}
              {step === 1 && <FinishStep onNext={finish} onBack={() => setStep(0)} pending={complete.isPending} />}
            </motion.div>
          </AnimatePresence>
        </div>
      </main>
    </div>
  )
}

// ===== Step 0: 欢迎 =====

function WelcomeStep({ onNext, onSkip }: { onNext: () => void; onSkip: () => void }) {
  return (
    <div className="text-center">
      <motion.div
        initial={{ scale: 0.85, opacity: 0 }} animate={{ scale: 1, opacity: 1 }}
        transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}
        className="mx-auto w-fit rounded-2xl p-4 border border-border"
        style={{ background: `linear-gradient(135deg, ${BRAND}22, transparent)` }}>
        <Logo size={32} style={{ color: BRAND }} />
      </motion.div>

      <h1 className="mt-6 text-3xl font-bold text-foreground tracking-tight">欢迎使用涨停狙击手</h1>
      <p className="mt-3 text-sm text-secondary leading-relaxed max-w-md mx-auto">
        面向 A 股的 AI 量化研究 + 模拟交易终端 —— 新闻驱动、连板/龙虎榜因子、量化模型进化训练、
        模拟盘复盘迭代。一切落脚于你能看到的前端。
      </p>

      <div className="mt-8 grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-left">
        {HIGHLIGHTS.map((h, i) => (
          <motion.div key={h.title}
            initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3, delay: 0.04 * i + 0.1 }} whileHover={{ y: -2 }}
            className="group flex items-start gap-2.5 rounded-card border border-border bg-surface/80 backdrop-blur-sm p-2.5 transition-colors hover:border-accent/30">
            <div className="rounded-lg bg-elevated/50 p-1.5 shrink-0">
              <h.icon className={`h-4 w-4 ${h.tint} transition-transform group-hover:scale-110`} />
            </div>
            <div className="min-w-0">
              <div className="text-xs font-medium text-foreground">{h.title}</div>
              <div className="mt-0.5 text-[11px] text-muted leading-snug line-clamp-2">{h.desc}</div>
            </div>
          </motion.div>
        ))}
      </div>

      <div className="mt-6 flex items-start gap-2 rounded-card border border-warning/30 bg-warning/10 px-3 py-2.5 text-left text-[11px] text-foreground/80 leading-relaxed">
        <ShieldCheck className="h-4 w-4 shrink-0 text-warning mt-px" />
        <span>
          数据源(必盈 Biying)与 AI(DeepSeek)在部署 <span className="font-mono">.env</span> 或
          <span className="text-foreground font-medium">「设置」</span>页配置。
          本产品仅供研究与模拟,<b>不下真实单、不构成投资建议</b>。
        </span>
      </div>

      <div className="mt-8 flex items-center justify-center gap-3">
        <button onClick={onNext}
          className="inline-flex items-center gap-2 px-6 h-11 rounded-xl bg-accent text-white text-sm font-semibold shadow-lg shadow-accent/20 hover:bg-accent/90 transition-all">
          开始使用 <ArrowRight className="h-4 w-4" />
        </button>
        <button onClick={onSkip}
          className="px-4 h-11 rounded-xl text-sm text-secondary hover:text-foreground hover:bg-elevated transition-colors">
          直接进入
        </button>
      </div>
    </div>
  )
}

// ===== Step 1: 完成 =====

function FinishStep({ onNext, onBack, pending }: { onNext: () => void; onBack: () => void; pending: boolean }) {
  const tips = [
    { icon: Newspaper, text: '「新闻」页:同步快讯,DeepSeek 分析涉及个股与情绪' },
    { icon: Boxes, text: '「量化模型」页:播种/进化训练,DSR/PBO 反过拟合' },
    { icon: Cable, text: '「交易」页:模拟盘下单,A股 T+1 + 真实成本' },
  ]
  return (
    <div className="text-center">
      <motion.div initial={{ scale: 0.85, opacity: 0 }} animate={{ scale: 1, opacity: 1 }}
        transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }} className="mx-auto w-fit">
        <div className="relative rounded-2xl p-5 border border-border"
          style={{ background: `linear-gradient(135deg, ${BRAND}22, transparent)` }}>
          <CheckCircle2 className="h-12 w-12 text-bear" />
          <motion.div animate={{ scale: [1, 1.4], opacity: [0.4, 0] }}
            transition={{ duration: 1.8, repeat: Infinity, ease: 'easeOut' }}
            className="absolute inset-5 rounded-full bg-bear/30" />
        </div>
      </motion.div>

      <h1 className="mt-6 text-2xl font-bold text-foreground">一切就绪!</h1>
      <p className="mt-2.5 text-sm text-secondary leading-relaxed max-w-md mx-auto">
        进入面板后,先在<span className="text-foreground font-medium">「设置 → 立即跑盘后管道」</span>
        拉取日K + 同步龙虎榜/新闻,数据就绪后即可开始研究与模拟。
      </p>

      <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.2 }}
        className="mt-5 flex items-start gap-2.5 rounded-card border border-accent/30 bg-accent/[0.06] px-4 py-3 text-left">
        <div className="rounded-lg bg-accent/15 p-1.5 shrink-0 mt-px"><Database className="h-4 w-4 text-accent" /></div>
        <div className="min-w-0">
          <div className="text-sm font-medium text-foreground">下一步:获取行情数据</div>
          <p className="mt-1 text-xs text-secondary leading-relaxed">
            盘后管道会拉取全 A 股日K(必盈)并计算指标(含连板/换手),同时同步龙虎榜与新闻。首次约数分钟。
          </p>
        </div>
      </motion.div>

      <div className="mt-4 space-y-2 text-left">
        {tips.map((t, i) => (
          <motion.div key={i} initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }}
            transition={{ duration: 0.3, delay: 0.1 * i + 0.3 }}
            className="flex items-center gap-3 rounded-card border border-border bg-surface/80 backdrop-blur-sm px-3.5 py-2.5">
            <div className="rounded-lg bg-accent/10 p-1.5 shrink-0"><t.icon className="h-3.5 w-3.5 text-accent" /></div>
            <span className="text-xs text-secondary">{t.text}</span>
          </motion.div>
        ))}
      </div>

      <div className="mt-8 flex items-center justify-between">
        <button onClick={onBack}
          className="inline-flex items-center gap-1.5 px-3 h-10 rounded-btn text-sm text-secondary hover:text-foreground transition-colors">
          <ArrowLeft className="h-4 w-4" /> 上一步
        </button>
        <button onClick={onNext} disabled={pending}
          className="inline-flex items-center gap-2 px-6 h-10 rounded-xl bg-accent text-white text-sm font-semibold shadow-lg shadow-accent/20 hover:bg-accent/90 disabled:opacity-60 transition-all">
          {pending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
          {pending ? '正在进入…' : '进入面板'}
        </button>
      </div>
    </div>
  )
}
