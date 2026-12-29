/**
 * 模型库 / 模型详情 / 交易页共用的小件与口径函数。
 *
 * 全部从原 `pages/Models.tsx` 与 `pages/Trading.tsx` **逐字迁出**(阶段1 改版只重排
 * 布局, 不改语义): 参数译名表、pct/pctDrawdown 的符号约定、生命周期判定、DSR 三态
 * 徽标(连同它那两轮审查的注释)、今日盈亏状态文案。两处各写一遍才是真正的隐患。
 */
import { toLocalYMD } from '@/lib/date'
import { pendingStart } from './duplicate'
import type { QuantModel } from '@/lib/api'

// ===== 数字格式(与迁出前逐字一致) =====

export function pct(n: number): string {
  return `${(n * 100).toFixed(1)}%`
}

export function fmtWinRate(winRate: number, nTrades: number): string {
  return nTrades === 0 ? DASH : pct(winRate)
}

export function pctDrawdown(n: number): string {
  return `${(Math.abs(n) * 100).toFixed(1)}%`
}
/** 涨跌色**只走主题令牌**(--bull/--bear), 不再写死 red-500/green-500。
 *
 * 写死的那两个值在亮色白底上只有 3.76:1(红) 与 2.28:1(绿), 都够不着 WCAG AA 的
 * 4.5:1 —— 白底是本平台的默认主题, 盈亏数字是整个后台最该被看清的一类字。令牌在
 * index.css 里分亮/暗两套(亮色 bull 4.80 / bear 4.96, 暗色 4.97 / 7.49), 随主题走,
 * 以后再调只改一处。 */
export function pnlClass(n: number): string {
  return n > 0 ? 'text-bull' : n < 0 ? 'text-bear' : 'text-secondary'
}
export function money(n: number): string {
  return n.toLocaleString('zh-CN', { maximumFractionDigits: 0 })
}
export function money2(n: number): string {
  return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
export function signMoney(n: number): string {
  return `${n > 0 ? '+' : ''}${money(n)}`
}
/** 带号的两位小数金额。money() 是 0 位小数(总资产那种量级), 单笔费用/兑现是元级,
 * 抹掉两位小数会把几毛钱的差异说没。 */
export function signMoney2(n: number): string {
  return `${n > 0 ? '+' : ''}${money2(n)}`
}
export function signPct(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return DASH
  return `${n > 0 ? '+' : ''}${(n * 100).toFixed(2)}%`
}
/** 最新价 / 成交价: **固定 2 位**。
 *
 * A 股最小报价单位就是 0.01 元, 价格天然是两位小数 —— 但 JS 的数字丢掉尾零, 直接
 * `{p.last_price}` 渲染出来就是 5.5 / 2.7 / 87.7 和 13.60 混排, 同一列里位数参差,
 * 扫一眼读不出大小关系。缺数据仍是「—」, 不补 0。 */
export function price(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return DASH
  return n.toFixed(2)
}
/** 平均持仓成本: **固定 3 位** —— 后端按 `round(avg, 3)` 落库, 多次建仓摊出来的
 * 均价本来就可能带第三位小数, 截到 2 位会显示成一个对不上账的数。 */
export function costPrice(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return DASH
  return n.toFixed(3)
}

export function signPctNum(p: number): string {
  return `${p > 0 ? '+' : ''}${p.toFixed(2)}%`
}
export function capTier(n: number | null | undefined): string {
  if (n == null) return DASH
  return `${(n / 10000).toFixed(0)}万`
}
/** 缺数据一律显示这个 —— 不用 0 冒充(0 与"没量过"在页面上长得一模一样)。 */
export const DASH = '—'
/** 自然日差(阶段1 拿不到交易日历, 用处都在 title 里注明"自然日")。 */
export function dayDiff(from: string, to: string): number | null {
  const a = Date.parse(`${from.slice(0, 10)}T00:00:00Z`)
  const b = Date.parse(`${to.slice(0, 10)}T00:00:00Z`)
  if (Number.isNaN(a) || Number.isNaN(b)) return null
  return Math.round((b - a) / 86_400_000)
}

// ===== 基因参数译名(迁出前逐字一致) =====

const PARAM_CN: Record<string, string> = {
  vr_min: '量比下限', vr_max: '量比上限', pos_max: '价格位置上限', pos_min: '价格位置下限',
  exit_mode: '出场方式', take_profit: '止盈', stop_loss: '止损', entry_delay_bars: '入场延迟',
  min_boards: '最少连板', turnover_max: '换手上限', turnover_min: '换手下限',
  chg_min: '最低涨幅', chg_max: '最高涨幅', news_window: '新闻窗口(天)', news_weight: '新闻权重',
  require_news: '仅要有新闻', categories: '新闻类别', sentiment: '情绪', engine: '引擎',
  max_positions: '最大持仓', holding_days: '持有天数', account_initial_cash: '初始资金',
}
const EXIT_CN: Record<string, string> = { next_open: '次日开盘卖', next_close: '次日收盘卖', stop: '盘中止盈损' }
export function paramCN(k: string): string { return PARAM_CN[k] || k }
export function paramVal(k: string, v: unknown): string {
  if (k === 'exit_mode') return EXIT_CN[String(v)] || String(v)
  if (k === 'require_news') return v ? '是' : '否'
  return String(v)
}

// ===== 操作审计译名(档案页事件流) =====

/** 审计事件的 actor 是后端内部码; 用户可见一律中文, 原码留在 title 里。
 *  `front:<用户>` 是后台网页操作, 前缀匹配; 未知码原样显示, 不猜。 */
export const AUDIT_ACTOR_CN: Record<string, string> = { store: '系统', remote_api: '远程任务' }
export function auditActorCN(actor: string): string {
  return AUDIT_ACTOR_CN[actor] ?? (actor.startsWith('front:') ? '后台操作' : actor)
}
/** 后端把远程任务名直接拼进 description(「远程任务: import_native」), 这里只替换
 *  那个英文任务名; 找不到译名的保留原样, 不遮掉。 */
export const REMOTE_TASK_CN: Record<string, string> = {
  import_native: '导入模型(原生备份)', set_backtest_curve: '写入回测曲线', archive_models: '归档模型',
  set_listed: '上架/下架', restart_trial: '重启试运行', set_display_text: '改展示文字',
  merge_vault: '合并产物库', backtest: '回测',
}
export function auditDescriptionCN(desc: string): string {
  return desc.replace(/远程任务: (\w+)/g, (whole, task: string) => REMOTE_TASK_CN[task] ? `远程任务: ${REMOTE_TASK_CN[task]}` : whole)
}

// ===== 生命周期(迁出前逐字一致) =====

/** 生命周期(单一维度, 综合 status+listed, 与后端状态机严格对齐):
 *  候选 →(开始试运行)→ 试运行中(自动交易攒交割, 用户端不可见)
 *  →(满3个交割日自动转正 / 手动上架)→ 已上架(用户可见可跟随)
 *  ⇄ 下架回试运行; 归档/退回候选 = 同时下架。来源(基座/进化)是出身, 不参与流转。 */
export function lifecycleOf(m: { status: string; listed?: boolean }): string {
  if (m.status === 'archived') return 'archived'
  if (m.listed) return 'listed'
  return m.status   // candidate | running | active(理论不含, 下架会回running)
}
export const STATUS_LABEL: Record<string, string> = { listed: '已上架', active: '启用中(未上架)', running: '试运行中', candidate: '候选', archived: '已归档' }

export const STATUS_CLS: Record<string, string> = {

  listed: 'bg-red-500/15 text-red-700 dark:text-red-400',
  active: 'bg-red-500/15 text-red-700 dark:text-red-400',
  running: 'bg-amber-500/15 text-amber-800 dark:text-amber-500',
  candidate: 'bg-blue-500/15 text-blue-700 dark:text-blue-400',
  archived: 'bg-secondary/15 text-secondary',
}
export const SOURCE_CN: Record<string, string> = { seed: '基座', evolution: '进化', gbdt: 'GBDT', nn: '神经网络', manual: '手工' }
const SOURCE_CLS: Record<string, string> = {
  evolution: 'bg-violet-500/15 text-violet-700 dark:text-violet-400',
  seed: 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-400',

  gbdt: 'bg-orange-500/15 text-orange-800 dark:text-orange-400',
  nn: 'bg-fuchsia-500/15 text-fuchsia-700 dark:text-fuchsia-400',
  manual: 'bg-secondary/15 text-secondary',
}

// 徽标不许折行: 列表表格 1024px 宽时状态列只剩 50 来px, 「已上架」会被拆成三行竖排。
export function StatusBadge({ m }: { m: { status: string; listed?: boolean; start_date?: string } }) {
  if (pendingStart(m, toLocalYMD())) return (
    <span className={`whitespace-nowrap rounded border border-amber-500/50 px-1.5 py-0.5 text-[10px] ${STATUS_CLS.running}`}>
      {m.listed ? '已上架 · 待开始' : '待开始'}
    </span>
  )
  const lc = lifecycleOf(m)
  return <span className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-medium ${STATUS_CLS[lc]}`}>{STATUS_LABEL[lc]}</span>
}
export function SourceBadge({ source }: { source: string }) {
  if (!SOURCE_CN[source]) return null
  return <span className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] ${SOURCE_CLS[source]}`}>{SOURCE_CN[source]}</span>
}

// ===== DSR 三态徽标(迁出前逐字一致, 注释一并搬来) =====

/** DSR 诚实徽标:防过拟合的 Deflated Sharpe(试验越多、越像挑出来的,越打折)。
 *
 * ⚠️ 三态只能读后端的 `dsr_evaluated`,**绝不能用 `dsr` 的值去猜**。因为 dsr===0
 * 在后端有三种完全不同的来路,而它们在数值上全部重合:
 *   ① 从没算过 —— 旧平台导入(api/models.py 不传 dsr)、回测失败;
 *   ② 算过判 0.0 —— overfit_stats 的 fail-closed(t<2 / denom<=0);
 *   ③ 算过，但正值经过舍入后也可能显示为 0.0。
 * 旧代码 `if (!m.dsr)` 把 ②③ 也说成「未计算」——最该被红牌罚下的模型,和从没量过的
 * 模型渲染成同一个灰色徽标,等于把最差的显示得比它实际更无害。
 *
 * ⚠️⚠️ 上一轮外部审查指过这一行,但给的修法是"改判 null/undefined" ——**那个修法有害,
 * 结论至今成立**:后端 `dsr` 是 `float = 0.0` 的 dataclass 默认值、compat 原样透传,
 * **永远不会给 null**,于是所有 ① 都会掉进"有值"分支被渲染成"量过了不合格",方向正好
 * 反了。本轮加的三态位才是对的那一面,两轮不矛盾 —— 别再绕回去改判 null。
 */
/** DSR 三态位: true=算过, false=没量过, null=状态未知(存量记录)。徽标与列表页共用这一个判定。
 *  undefined(后端还没这个字段的老响应)与 null 同等对待 = 未知;但 dsr>0 本身就能
 *  证明算过(正数只可能由一次真实计算产出),这一条兜底不是猜。 */
export function dsrEvaluated(m: QuantModel['metrics']): boolean | null {
  return m.dsr_evaluated ?? (m.dsr > 0 ? true : null)
}
/** 「状态未知」的说明: 徽标的 title 与列表页夏普后的「?」共用同一段话。 */
export function dsrUnknownHint(nTrials: number): string {
  return 'DSR 状态未知:这是三态位上线之前入库的存量记录,且它的 DSR=0.00 —— '
    + '无法区分「从没算过」和「算过但被试验次数打折到 0」,信息已经丢了,所以不替它下结论。'
    + `重新回测一次即可确定。试验次数 ${nTrials}。`
}

/** 盘中新闻/GBDT/神经网络组合这类模型不走日线回测, 永远算不出 DSR —— 此时「未知/未计算」都是误导。 */
export const DSR_NA_HINT = 'DSR 不适用:该模型是盘中/外部调仓类(盘中新闻、GBDT、神经网络组合), 不走日线回测, '
  + '没有 Deflated Sharpe。它的夏普来自训练时自己的评估, 不能用 DSR 判断是否过拟合。'

export function DsrBadge({ m, applicable = true }: { m: QuantModel['metrics']; applicable?: boolean }) {
  const evaluated = dsrEvaluated(m)
  const base = 'inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-medium'

  if (!applicable) {
    return <span className={`${base} bg-secondary/10 text-secondary`} title={DSR_NA_HINT}>DSR 不适用</span>
  }

  if (evaluated === false) {
    return (
      <span className={`${base} bg-secondary/15 text-secondary`}
        title={'DSR 未计算:该模型的训练路径没有产出 Deflated Sharpe(旧平台导入 / 回测失败 / 盘中进化路径不算)。'
          + `这是"没量过",不是"量过了不合格"。试验次数 ${m.n_trials} —— 试验越多,未经打折的夏普越可能是挑出来的噪声。`}>
        DSR 未计算
      </span>
    )
  }
  if (evaluated === null) {
    return (
      <span className={`${base} border border-dashed border-secondary/50 bg-transparent text-secondary`}
        title={dsrUnknownHint(m.n_trials)}>
        DSR 状态未知
      </span>
    )
  }
  // 以下都是**算过**的。dsr 显示两位小数,<0.005 会显示成 0.00 —— 那不是"没算",
  // 而是打折后几乎归零,单独给一句话说明,避免用户按老印象读成"未计算"。
  const good = m.dsr_significant
  const zeroed = m.dsr < 0.005
  const cls = good ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'
    : 'bg-amber-500/15 text-amber-800 dark:text-amber-400'
  return (
    <span className={`${base} ${cls}`}
      title={zeroed
        ? `已计算:按 ${m.n_trials} 次试验打折后 DSR≈0(原始值可能小到 1e-14,四舍五入才成 0.00)——`
          + '几乎没有该模型存在真实 edge 的证据。注意这**不是**"未计算"。'
        : 'Deflated Sharpe Ratio:对搜索次数做诚实打折后,该模型有真实 edge 的概率。越接近 1 越可信;试验越多要求越苛刻。'}>
      DSR {m.dsr.toFixed(2)}{good ? ' ✓' : zeroed ? ' ✗' : ''}
    </span>
  )
}

export function PboBadge({ m }: { m: QuantModel['metrics'] }) {
  if (m.pbo == null) return null
  return (
    <span className={`inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] font-medium ${m.pbo_overfit
      ? 'bg-red-500/15 text-red-700 dark:text-red-400'
      : 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'}`}
      title="PBO(回测过拟合概率):>0.5 说明该模型的样本内优势大概率是过拟合出来的。越低越好。">
      PBO {m.pbo.toFixed(2)}
    </span>
  )
}

// ===== 今日盈亏(从 Trading.tsx 迁出, 文案逐字一致) =====

export interface ModelAccount {
  id: string; name: string; source: string; initial_capital: number; engine: string
  total_asset: number; cash: number; market_value: number; total_pnl: number; total_pnl_pct: number
  n_positions: number; today_trades: number; n_trades_total: number
  today_pnl: number | null; today_pnl_pct: number | null
  today_pnl_status: 'ok' | 'no_baseline' | 'cost_fallback_baseline' | 'unpriced'
  today_pnl_base_date: string | null
}

/** 今日盈亏拿不到数字时的原因 — 后端给状态码, 这里只翻译, 不自己判定。 */
export const TODAY_PNL_HINT: Record<ModelAccount['today_pnl_status'], string> = {
  ok: '',
  no_baseline: '无上一交易日收盘权益快照(新模型或当日尚未建仓), 不显示 0 以免与"今天持平"混淆',
  cost_fallback_baseline: '基线那天有持仓未取到价, 按成本价计入 — 今日盈亏含误差',
  unpriced: '今日有持仓未取到最新价, 总资产会回退成本价 — 算出的今日盈亏不可信',
}

// ===== 小件 =====

/** 六格指标小卡(原 Models.tsx 的 Metric, 逐字迁出)。 */
export function Metric({ label, value, cls }: { label: string; value: string; cls: string }) {
  return (
    <div className="rounded border border-border bg-base p-2">
      <div className="text-[10px] text-secondary">{label}</div>
      <div className={`mt-0.5 text-sm font-semibold ${cls}`}>{value}</div>
    </div>
  )
}


export function SecurityName({ name, code }: { name?: string; code: string }) {
  if (!name) return <span className="font-mono">{code}</span>
  return <>{name} <span className="font-mono text-secondary">{code}</span></>
}

/** 缺数据占位: 显示「—」并把"为什么没有"挂在 title 上, 不留白也不填 0。 */
export function Dash({ why }: { why: string }) {
  return <span className="cursor-help text-secondary" title={why}>{DASH}</span>
}

/** 超额收益列 —— 后端给 excess_status, 这里只翻译, 不自己判定可不可解读。
 *
 * 三种不可解读的情形显示「—」而不是数字: 基准不可用 / 暴露未知 / excess 本身为 null。
 * low_exposure 会显示数字但**必须**带警示: 平均暴露不足 50% 时超额主要来自空仓
 * 躲跌(现金效应), 把它当成"选股跑赢大盘"会读错。 */
export function ExcessCell({ b }: { b?: { excess: number | null; excess_status: string; reason?: string
  exposure?: { avg_exposure: number | null } } | null }) {
  if (!b || b.excess == null || b.excess_status === 'unavailable' || b.excess_status === 'exposure_unknown') {
    const why = !b ? '没有基准数据'
      : b.excess_status === 'exposure_unknown' ? '算不出该模型的平均市场暴露, 超额无法解读'
      : b.reason || '同期市场基准不可用'
    return <Dash why={why} />
  }
  const low = b.excess_status === 'low_exposure'
  const exp = b.exposure?.avg_exposure
  return (
    <span className={`font-mono ${pnlClass(b.excess)}`}
      title={low
        ? `超额 ${signPct(b.excess)}, 但平均暴露仅 ${exp != null ? (exp * 100).toFixed(0) + '%' : '不足 50%'} —— 这个超额主要是空仓躲跌的现金效应, 不等于选股跑赢大盘`
        : `相对同期市场的超额收益(暴露≥50%, 可解读)`}>
      {signPct(b.excess)}{low && <span className="ml-0.5 text-warning">⚠</span>}
    </span>
  )
}
