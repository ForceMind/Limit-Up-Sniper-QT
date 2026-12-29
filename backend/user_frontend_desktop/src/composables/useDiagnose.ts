import { reactive } from 'vue'
import { networkErrorText, readErrorDetail } from '@/api/client'
import { useAuth } from './useAuth'
import { useSession } from './useSession'



export type DiagPhase = 'loading' | 'streaming' | 'done' | 'error'

interface DiagState {
  open: boolean
  code: string
  name: string
  phase: DiagPhase
  /** 已收到的正文全量, 用于"已 N 字"计数 —— 不直接绑定渲染, 渲染读节流后的 renderText */
  content: string
  /** 节流渲染用的文本(~120ms 合并一次, done/error 时强制补齐), 绑定 MarkdownBody */
  renderText: string
  summary: string
  /** 中文错误话; 空串 = 没出错 */
  error: string
  cached: boolean
  /** 报告生成时间(服务端 ISO 串), 冷却计算与显示都以它为准, 不用本地点击时间 */
  generatedAt: string
  cooldownMsg: string
  loadingMsg: string
  loadingPct: number
}

const diag = reactive<DiagState>({
  open: false,
  code: '',
  name: '',
  phase: 'loading',
  content: '',
  renderText: '',
  summary: '',
  error: '',
  cached: false,
  generatedAt: '',
  cooldownMsg: '',
  loadingMsg: '',
  loadingPct: 0,
})

/** 请求代际。每次 openDiagnose 都 +1 并中止上一条流, 连点两只股票时旧流的
 *  delta/error/done 不得再写 diag(否则报告串股) —— 循环体每读一次都要重新核对。 */
let gen = 0
let abortCtrl: AbortController | null = null
let mdTimer: number | null = null
let loadingTimer: number | null = null

const session = useSession()
const auth = useAuth()


const LOADING_STEPS: Array<[number, string]> = [
  [0, '正在读取日 K 与技术指标…'],
  [1200, '正在计算压力位与支撑位…'],
  [2600, '正在读取财务数据…'],
  [4200, '正在把行情与财务交给 AI…'],
  [7000, 'AI 正在研判技术面与量价…'],
  [14000, 'AI 正在交叉验证基本面…'],
  [22000, 'AI 正在整理买卖区间与操作建议…'],
  [32000, '快好了，正在收尾…'],
]

function startLoadingAnim(): void {
  stopLoadingAnim()
  const t0 = Date.now()
  diag.loadingMsg = LOADING_STEPS[0][1]
  diag.loadingPct = 0
  loadingTimer = window.setInterval(() => {
    const el = Date.now() - t0
    for (let i = LOADING_STEPS.length - 1; i >= 0; i--) {
      if (el >= LOADING_STEPS[i][0]) {
        diag.loadingMsg = LOADING_STEPS[i][1]
        break
      }
    }
    diag.loadingPct = Math.min(92, diag.loadingPct + (92 - diag.loadingPct) * 0.04 + 0.6)
  }, 400)
}

function stopLoadingAnim(): void {
  if (loadingTimer !== null) {
    window.clearInterval(loadingTimer)
    loadingTimer = null
  }
}

/**
 * Markdown 节流渲染(~120ms 合并一次)。原因与移动端 _scheduleMdRender 注释一致:
 * 每个 delta 都重渲是 O(n²)(报告越长, 每次重渲的内容越多), 长报告会卡; 节流后
 * 渲染次数与报告长度无关, 观感仍然连续。
 */
function scheduleRender(): void {
  if (mdTimer !== null) return
  mdTimer = window.setTimeout(() => {
    mdTimer = null
    diag.renderText = diag.content
  }, 120)
}

function flushRender(): void {
  if (mdTimer !== null) {
    window.clearTimeout(mdTimer)
    mdTimer = null
  }
  diag.renderText = diag.content
}

/** 生成时间 → 「HH:MM」。诊断报告按当日缓存(后端 today TTL, 见文件头协议说明),
 *  不需要显示日期; 解析不出来时退回原串截断, 不显示 Invalid Date。 */
function fmtDiagTime(iso: string): string {
  if (!iso) return '今日'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ')
  const p = (n: number): string => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}`
}

interface DiagLine {
  type?: unknown
  summary?: unknown
  cached?: unknown
  generated_at?: unknown
  content?: unknown
  message?: unknown
}

async function runDiagnose(code: string, name: string, force: boolean): Promise<void> {
  const my = ++gen
  if (abortCtrl) {
    try {
      abortCtrl.abort()
    } catch {
      /* 忽略: 中止一个可能已经结束的请求 */
    }
  }
  const ac = new AbortController()
  abortCtrl = ac

  diag.open = true
  diag.code = code
  diag.name = name
  diag.content = ''
  diag.renderText = ''
  diag.summary = ''
  diag.error = ''
  diag.phase = 'loading'
  diag.cached = false
  diag.generatedAt = ''
  diag.cooldownMsg = ''
  startLoadingAnim()

  try {
    const res = await fetch('/api/quant/diagnose', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/x-ndjson' },
      signal: ac.signal,
      body: JSON.stringify({ symbol: code, name, force_refresh: force }),
    })
    if (my !== gen) return
    if (!res.ok || !res.body) {
      const msg = await readErrorDetail(res)
      if (my !== gen) return
      stopLoadingAnim()
      diag.error = msg
      diag.phase = 'error'
      return
    }

    const reader = res.body.getReader()
    const dec = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (my !== gen) {
        try {
          void reader.cancel()
        } catch {
          /* 忽略 */
        }
        return
      }
      if (done) break
      buf += dec.decode(value, { stream: true })
      let i: number
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).trim()
        buf = buf.slice(i + 1)
        if (!line) continue
        let j: DiagLine
        try {
          j = JSON.parse(line) as DiagLine
        } catch {
          continue // 跳过坏行, 与移动端一致
        }
        if (j.type === 'meta') {
          diag.summary = typeof j.summary === 'string' ? j.summary : ''
          diag.cached = j.cached === true
          diag.generatedAt = typeof j.generated_at === 'string' ? j.generated_at : ''
        } else if (j.type === 'delta') {
          if (diag.phase === 'loading') stopLoadingAnim()
          diag.content += typeof j.content === 'string' ? j.content : ''
          diag.phase = 'streaming'
          scheduleRender()
        } else if (j.type === 'error') {
          stopLoadingAnim()
          diag.error = typeof j.message === 'string' && j.message ? j.message : '分析失败'
          diag.phase = 'error'
          return
        } else if (j.type === 'done') {
          stopLoadingAnim()
          diag.phase = 'done'
          flushRender()
        }
      }
    }
    if (my !== gen) return
    stopLoadingAnim()
    // 走到这里说明流正常关闭且没有收到 error 行(那条分支已经 return 过了) ——
    // 按有没有收到过正文分类成 done/error, 与移动端同名判断意图一致。
    diag.phase = diag.content ? 'done' : 'error'
    flushRender()
    if (diag.phase === 'error') diag.error = diag.error || '分析未返回内容，请稍后重试'
  } catch (e) {
    if (my !== gen) return
    stopLoadingAnim()
    if (e instanceof DOMException && e.name === 'AbortError') return
    diag.error = networkErrorText(e)
    diag.phase = 'error'
  }
}

/**
 * 打开诊断。未登录(或身份未知)时不发请求, 直接跳登录弹层 —— 与移动端 diagnose()
 * 顶部 `if (!this.auth.token) return this.openAuth('login')` 同一行为。
 */
function openDiagnose(code: string, name: string, force = false): void {
  if (session.state.value !== 'authenticated') {
    auth.openAuth('login')
    return
  }
  void runDiagnose(code, name || '', force)
}

/**
 * 重新分析: 15 分钟冷却, 基准是**报告生成时间**而不是"上次点击时间"(与移动端
 * reDiagnose 同一理由 —— 后者换设备/刷新页面后会失忆, 前者来自服务端报告本身,
 * 换哪儿看都一致)。
 */
function reDiagnose(): void {
  const genTime = diag.generatedAt ? new Date(diag.generatedAt).getTime() : 0
  const ageMs = genTime ? Date.now() - genTime : Infinity
  const COOLDOWN = 15 * 60 * 1000
  if (ageMs < COOLDOWN) {
    const left = Math.max(1, Math.ceil((COOLDOWN - ageMs) / 60000))
    diag.cooldownMsg =
      `本报告 ${fmtDiagTime(diag.generatedAt)} 刚生成，${left} 分钟后可重新分析。` +
      '个股的行情与财务数据每个交易日盘后更新一次，短时间内重新分析不会带来新的信息。'
    return
  }
  diag.cooldownMsg = ''
  openDiagnose(diag.code, diag.name, true)
}

function closeDiagnose(): void {
  diag.open = false
}

export function useDiagnose() {
  return { diag, openDiagnose, reDiagnose, closeDiagnose, fmtDiagTime }
}
