// 全部对外类型(P4-3: 原 api.ts 的两个类型段合并于此)


// ===== Capabilities =====
export interface CapabilityLimits {
  rpm: number | null
  batch: number | null
  subscribe: number | null
}

/** AI 策略配置预览(生成/微调返回): 配置 + 多维校验 + 干跑闸结果 */
export interface AiConfigPreview {
  config: Record<string, any>
  valid: boolean
  errors: string[]
  dry_run: { ok: boolean | null; reason: string; picked: number }
}

export interface CapabilitiesResponse {
  label: string
  capabilities: Record<string, CapabilityLimits>
}

// ===== Financials =====
export interface FinancialStatus {
  available: boolean
  tables: Record<string, { rows: number; symbols: number }>
  last_sync: Record<string, string>
  /** 服务端是否正在同步(手动触发)——驱动"同步中"UI 并防重复点击 */
  syncing?: boolean
}

export interface FinancialMetricRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  eps_basic?: number | null
  eps_diluted?: number | null
  bps?: number | null
  ocfps?: number | null
  roe?: number | null
  roe_diluted?: number | null
  roa?: number | null
  gross_margin?: number | null
  net_margin?: number | null
  debt_to_asset_ratio?: number | null
  revenue_yoy?: number | null
  net_income_yoy?: number | null
  operating_cash_to_revenue?: number | null
  inventory_turnover?: number | null
  [key: string]: any
}

export interface FinancialIncomeRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  revenue?: number | null
  operating_cost?: number | null
  operating_profit?: number | null
  total_profit?: number | null
  net_income?: number | null
  net_income_attributable?: number | null
  basic_eps?: number | null
  diluted_eps?: number | null
  [key: string]: any
}

export interface FinancialBalanceSheetRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  total_assets?: number | null
  total_current_assets?: number | null
  cash_and_equivalents?: number | null
  total_liabilities?: number | null
  total_equity?: number | null
  equity_attributable?: number | null
  [key: string]: any
}

export interface FinancialCashFlowRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  net_operating_cash_flow?: number | null
  net_investing_cash_flow?: number | null
  net_financing_cash_flow?: number | null
  capex?: number | null
  net_cash_change?: number | null
  [key: string]: any
}

/** AI 财务分析历史报告 */
export interface AiFinancialReport {
  id: string
  symbol: string
  name: string
  focus: string
  content: string
  periods?: number
  summary?: string
  created_at: string
}

// ===== 个股分析 =====
export type LevelType = 'sr' | 'pivot' | 'extreme' | 'boll' | 'keltner_s' | 'keltner_m' | 'keltner_l' | 'atr_stop' | 'gap' | 'fib' | 'round'

export interface PriceLevel {
  value: number
  label: string
  type: LevelType
  side: 'resistance' | 'support' | 'neutral'
  strength?: 'strong' | 'medium' | 'weak'
  /** 档位(仅 pivot 有):0=P, 1=R1/S1, 2=R2/S2, 3=R3/S3。前端按"显示到第几档"过滤。 */
  rank?: number
}

/** 带状曲线指标(布林带/Keltner/ATR)的每日时间序列,与 dates 对齐。 */
export interface LevelSeries {
  boll?: { upper: (number | null)[]; lower: (number | null)[]; mid?: (number | null)[] }
  keltner_s?: { upper: (number | null)[]; lower: (number | null)[] }
  keltner_m?: { upper: (number | null)[]; lower: (number | null)[] }
  keltner_l?: { upper: (number | null)[]; lower: (number | null)[] }
  atr?: { stop_loss: (number | null)[]; take_profit: (number | null)[] }
}

export interface StockLevels {
  levels: Record<LevelType, PriceLevel[]>
  close: number | null
  summary: string
  symbol: string
  /** dates 与 series 对齐;前端按自身 rows 的日期映射,缺失填 null */
  dates?: string[]
  series?: LevelSeries
}

export interface AiStockReport {
  id: string
  symbol: string
  name: string
  focus: string
  content: string
  summary?: string
  close?: number | null
  levels?: Record<LevelType, PriceLevel[]>
  created_at: string
}

// ===== Kline =====
export interface MinuteKlineRow {
  datetime: string
  open: number
  high: number
  low: number
  close: number
  volume: number
  amount: number
}

export interface KlineRow {
  symbol?: string
  date: string
  open: number
  high: number
  low: number
  close: number
  volume?: number
  change_pct?: number
  ma5?: number | null
  ma20?: number | null
  ma60?: number | null
  macd_dif?: number | null
  macd_dea?: number | null
  macd_hist?: number | null
  rsi_14?: number | null
  vol_ratio_5d?: number | null
  [key: string]: any
}

// ===== Watchlist =====
export interface WatchlistEntry {
  symbol: string
  added_at: string
  note?: string
  name?: string | null
}

export interface Quote {
  symbol: string
  price?: number
  pct?: number
  close?: number
  change_pct?: number
  [key: string]: any
}

export interface IndexInstrument {
  symbol: string
  name?: string | null
  code?: string | null
  asset_type?: 'index'
  [key: string]: any
}

export interface FundInstrument {
  symbol: string
  name?: string | null
  code?: string | null
  exchange?: string | null
  asset_type?: 'etf'
  [key: string]: any
}

export interface IndexQuote {
  symbol: string
  name?: string | null
  last_price?: number | null
  close?: number | null
  prev_close?: number | null
  change_pct?: number | null
  change_amount?: number | null
  open?: number | null
  high?: number | null
  low?: number | null
  volume?: number | null
  amount?: number | null
  timestamp?: number | null
  [key: string]: any
}

// ===== Screener =====
export interface ScreenerStrategy {
  id: string
  name: string
  description: string
  source?: string
}

export interface ScreenerResult {
  as_of: string
  strategy: string | null
  rows: any[]
  total: number
  elapsed_ms: number
}

export interface MarketSnapshotRow {
  symbol: string
  name?: string | null
  close?: number | null
  change_pct?: number | null
  amount?: number | null
  volume?: number | null
  turnover_rate?: number | null
  vol_ratio_5d?: number | null
  total_shares?: number | null
  float_shares?: number | null
  market_cap?: number | null
  float_market_cap?: number | null
  consecutive_limit_ups?: number | null
  [key: string]: any
}

export interface OverviewDimensionRankItem {
  name: string
  count: number
  avg_pct: number
  up_count: number
  down_count: number
  amount: number
  leader?: {
    symbol?: string | null
    name?: string | null
    change_pct?: number | null
  } | null
}

export interface OverviewMarket {
  as_of: string | null
  data_ts?: number | null   // 行情精确时间(秒时间戳): 实时=快照拉取时刻; 盘后=null(用 as_of 天级)
  data_stale?: boolean      // 实时快照延时(数据源拉取滞后): true→标"延时"而非"实时"
  quote_status: {
    enabled?: boolean
    running?: boolean
    quote_age_ms?: number | null
    is_trading_hours?: boolean
    [key: string]: any
  }
  indices: IndexQuote[]
  breadth: {
    total: number
    up: number
    down: number
    flat: number
    up_pct: number
    down_pct: number
    avg_pct?: number | null
    median_pct?: number | null
    strong_up?: number
    strong_down?: number
  }
  amount: { total: number; avg: number }
  boards: { board: string; count: number; up: number; down: number; up_pct: number; amount: number }[]
  limit: { limit_up: number; broken: number; failed: number; limit_down: number; max_boards: number; seal_rate?: number; tiers: { boards: number; count: number }[]; sealed_ready?: boolean; fake_up?: number; fake_down?: number }
  distribution: { label: string; count: number; pct: number }[]
  trend: { above_ma5: number; above_ma20: number; above_ma60: number; above_ma5_pct: number; above_ma20_pct: number; above_ma60_pct: number; new_high: number; new_low: number }
  activity: { avg_turnover: number; high_turnover: number; high_vol_ratio: number; vol_ratio: number }
  /** 日线因子(均线站位/新高低/炸板/量比)的数据源状态: ok=上一交易日; stale=改用更早的日子; unavailable=没有合格数据, 页面显示"—" */
  daily_factors?: { as_of_used: string | null; status: 'ok' | 'stale' | 'unavailable'; reason: string }
  radar: { key: string; label: string; value: number }[]
  emotion: { score: number; label: string }
  top_gainers: MarketSnapshotRow[]
  top_losers: MarketSnapshotRow[]
  turnover_leaders: MarketSnapshotRow[]
  active_leaders: MarketSnapshotRow[]
  concept_rank: { leading: OverviewDimensionRankItem[]; lagging: OverviewDimensionRankItem[] }
  industry_rank: { leading: OverviewDimensionRankItem[]; lagging: OverviewDimensionRankItem[] }
}

// ===== 概念涨幅轮动矩阵 =====
// dates: 日期字符串列表(最新在最前); columns: {日期: [[概念名, 涨幅小数], ...]} 每列各自降序
export interface RpsRotationData {
  dates: string[]
  columns: Record<string, [string, number][]>
  concept_count: number
}

export interface RotationStageItem {
  concept: string
  rank_pct: number
  avg_pct_today: number
  rank_delta: number | null
}
export interface RotationStagesData {
  available?: boolean
  hint?: string
  as_of: string | null
  ref_date: string | null
  stages: Record<'启动期' | '加速期' | '退潮期' | '低迷期', RotationStageItem[]>
  stage_totals: Record<'启动期' | '加速期' | '退潮期' | '低迷期', number>
  concept_count: number
}

// ===== 大盘复盘 =====
export interface AiReviewReport {
  id: string
  as_of: string
  focus?: string
  content: string
  summary?: string
  emotion_score?: number | null
  emotion_label?: string
  created_at: string
}

// ===== Strategy Engine =====
export interface StrategyParamDef {
  id: string
  label: string
  type: 'float' | 'int' | 'select' | 'bool'
  default: number | string | boolean
  min?: number
  max?: number
  step?: number
  options?: string[]
}

export interface StrategyDetail {
  id: string
  name: string
  description: string
  tags: string[]
  source: 'builtin' | 'custom' | 'ai'
  version: string
  basic_filter: Record<string, any>
  params: StrategyParamDef[]
  params_defaults: Record<string, any>
  scoring: Record<string, number>
  entry_signals: string[]
  exit_signals: string[]
  stop_loss: number | null
  take_profit: number | null
  trailing_stop: number | null
  trailing_take_profit_activate: number | null
  trailing_take_profit_drawdown: number | null
  max_hold_days: number | null
  display_limit?: number
  alerts: { field: string; op?: string; value?: number; message: string }[]
  order_by: string
  descending: boolean
  limit: number
}

// ===== Custom Signals (自定义信号) =====
export interface CustomSignalCondition {
  left: string     // 字段名
  op: string       // > >= < <= == !=
  right: string    // "field:xxx" 或数字字符串
}

export interface CustomSignal {
  id: string
  name: string
  kind: 'entry' | 'exit' | 'both'
  conditions: CustomSignalCondition[]
  enabled: boolean
}

export interface CustomSignalOptions {
  fields: { key: string; label: string }[]
  operators: string[]
  kinds: { key: string; label: string }[]
}

// ===== Monitor (监控规则 + 触发记录) =====
export interface MonitorCondition {
  field: string
  op: string              // truth | > >= < <= == !=
  value?: number | null   // op 非 truth 时必填
}

export interface MonitorRule {
  id: string
  name: string
  enabled: boolean
  type: 'strategy' | 'signal' | 'price' | 'market'
  scope: 'symbols' | 'all' | 'sector'
  symbols: string[]
  sector?: string | null
  strategy_id?: string | null
  direction: 'entry' | 'exit' | 'both'
  conditions: MonitorCondition[]
  logic: 'and' | 'or'
  cooldown_seconds: number
  severity: 'info' | 'warn' | 'critical'
  message: string
  webhook_url?: string
  webhook_enabled?: boolean
  created_at?: string
}

export interface MonitorRuleOptions {
  threshold_fields: { key: string; label: string }[]
  builtin_signals: { key: string; label: string }[]
  custom_signals: { key: string; label: string }[]
  operators: string[]
  types: { key: string; label: string }[]
  scopes: { key: string; label: string }[]
  logics: { key: string; label: string }[]
  severities: { key: string; label: string }[]
  directions: { key: string; label: string }[]
}

export interface AlertEvent {
  ts: number
  rule_id?: string
  rule_name?: string
  source: string
  type: string
  symbol?: string
  name?: string | null
  message: string
  price?: number | null
  change_pct?: number | null
  signals?: string[]
  severity?: string
  strategy_id?: string
  conditions?: MonitorCondition[]
  logic?: 'and' | 'or'
}

/** 生成监控规则 id (时间戳 + 随机后缀), 用户无需手动填写。 */
export function genRuleId(): string {
  const ts = Date.now().toString(36)
  const rand = Math.random().toString(36).slice(2, 6)
  return `mr_${ts}_${rand}`
}

// ===== Limit Ladder =====
export interface LimitLadderStock {
  symbol: string
  name?: string | null
  close?: number | null
  change_pct?: number | null
  consecutive_limit_ups?: number | null
  consecutive_limit_downs?: number | null
  status?: 'limit_up' | 'broken' | 'failed' | 'limit_down' | 'recovery' | null
  /** 五档 sealed: real=真封板, fake=假涨停(已归炸板), pending=待确认, null=降级/无能力 */
  sealed_status?: 'real' | 'fake' | 'pending' | null
  /** 封单量(买一/卖一量), 仅真封板有值 */
  sealed_vol?: number | null
}

export interface LimitLadderTier {
  boards: number
  count: number
  stocks: LimitLadderStock[]
}

export interface LimitLadderResult {
  as_of: string
  tiers: LimitLadderTier[]
  /** 数据来源: enriched(自算) | ztgc(必盈涨停股池, 盘中兜底) */
  source?: string
  /** 连板晋级率 P(n板→n+1板)%, 按连板数索引(item2) */
  promotion_rates?: Record<number, number>
  /** 双方向涨跌停计数(修正后, 不论当前 direction) */
  counts?: { up: number; down: number }
  /** 双方向涨跌停原始计数(修正前, 供弹窗对比) */
  counts_raw?: { up: number; down: number }
  /** sealed 数据是否就绪(false→前端显示降级标识) */
  sealed_ready?: boolean
  /** sealed 数据 age(秒), null=盘后定版或无数据 */
  sealed_age?: number | null
  /** sealed 修正统计: real=真封板, fake=假涨停(归炸板), pending=待确认 */
  sealed_counts?: { real: number; fake: number; pending: number }
  /** 涨停侧 sealed 明细 */
  sealed_counts_up?: { real: number; fake: number; pending: number }
  /** 跌停侧 sealed 明细 */
  sealed_counts_down?: { real: number; fake: number; pending: number }
}

// ===== Backtest =====
export interface BacktestResult {
  run_id: string
  config: any
  stats: Record<string, any>
  equity_curve: { date: string; value: number }[]
  trades: any[]
  per_symbol_stats: { symbol: string; total_return: number }[]
}

// ===== Factor Backtest =====
export interface FactorColumn {
  id: string
  label: string
  group: string
  desc: string
}

export interface GroupStat {
  group: number
  label: string
  total_return: number
  annual_return: number
  max_drawdown: number
  sharpe: number
  win_rate: number
}

export interface FactorBacktestResult {
  run_id: string
  config: Record<string, any>
  ic_mean: number | null
  ic_std: number | null
  ir: number | null
  ic_win_rate: number | null
  ic_series: { date: string; ic: number }[]
  group_stats: GroupStat[]
  group_nav: Record<string, any>[]
  long_short_stats: Record<string, any>
  long_short_nav: { date: string; value: number }[]
  elapsed_ms: number
  n_symbols: number
  n_dates: number
  error: string | null
}

// ===== Strategy Backtest =====
export interface StrategyBacktestTrade {
  symbol: string
  name?: string
  entry_date: string
  exit_date: string
  entry_price: number
  exit_price: number
  pnl_pct: number
  duration: number
  exit_reason: string
  shares?: number
  lots?: number
  position_pct?: number
  entry_value?: number
  exit_value?: number
  pnl_amount?: number
  entry_score?: number | null
  entry_signal_date?: string | null
  exit_signal_date?: string | null
  blocked_exit_days?: number
}

export interface StrategyBacktestResult {
  run_id: string
  config: Record<string, any>
  stats: Record<string, any>
  equity_curve: { date: string; value: number; cash?: number; positions?: number; exposure?: number }[]
  drawdown_curve: { date: string; value: number }[]
  benchmark_curve?: { date: string; value: number; close?: number; name?: string; symbol?: string }[]
  trades: StrategyBacktestTrade[]
  per_symbol_stats: {
    symbol: string
    n_trades: number
    total_return: number
    win_rate: number
    best: number
    worst: number
  }[]
  strategy_info: {
    id: string
    name: string
    description: string
    entry_signals: string[]
    exit_signals: string[]
    stop_loss: number | null
    take_profit: number | null
    trailing_stop: number | null
    trailing_take_profit_activate: number | null
    trailing_take_profit_drawdown: number | null
    score_min: number | null
    score_max: number | null
    max_hold_days: number | null
    source: string
  }
  elapsed_ms: number
  error: string | null
}

// ===== Settings =====

export interface SettingsState {
  mode: 'none' | 'free' | 'api_key'
  biying_license_masked?: string
  has_biying_license?: boolean
  tier_label: string
  current_endpoint: string
  probe_log: string[]
  missing_caps: string[]
  extras_caps: string[]
  // 首次使用引导
  onboarding_completed: boolean
  // AI 配置
  ai_provider: string
  ai_base_url: string
  ai_api_key_masked: string
  has_ai_key: boolean
  ai_configured?: boolean
  ai_model: string
  ai_codex_command?: string
  ai_api_style?: string
  ai_thinking_effort?: string
  ai_sequential?: boolean
  ai_user_agent: string
}


export interface Preferences {
  realtime_quotes_enabled: boolean
  indices_nav_pinned: boolean
  minute_sync_enabled: boolean
  minute_sync_days: number
  daily_data_provider?: string
  adj_factor_provider?: string
  minute_data_provider?: string
  realtime_data_provider?: string
  realtime_watchlist_symbols?: string[]
  realtime_pull_stock?: boolean
  realtime_pull_etf?: boolean
  realtime_pull_index?: boolean
  realtime_index_mode?: 'core' | 'all'
  realtime_index_symbols?: string[]
  pipeline_pull_a_share: boolean
  pipeline_pull_etf: boolean
  pipeline_pull_index: boolean
  pipeline_index_symbols: string
  pipeline_schedule: { hour: number; minute: number }
  instruments_schedule: { hour: number; minute: number }
  enriched_batch_size: number
  index_daily_batch_size: number
  limit_ladder_monitor_enabled: boolean
  depth_polling_interval: number
  depth_finalize_time: { hour: number; minute: number }
  review_schedule: { enabled: boolean; hour: number; minute: number }
  review_push_channels: string[]
  sse_refresh_pages: Record<string, boolean>
  strategy_monitor_enabled: boolean
  strategy_monitor_ids: string[]
  system_notify_enabled: boolean
  feishu_webhook_url?: string
  feishu_webhook_secret?: string
  webhook_enabled_default?: boolean
  sidebar_index_symbols: string[]
  nav_order: string[]
  nav_hidden: string[]
  screener_auto_run: boolean
}

// ===== Strategy Alert =====
export interface StrategyAlertEvent {
  source: 'strategy' | 'depth'
  type: string
  strategy_id?: string
  symbol?: string
  name?: string | null
  message: string
  price?: number | null
  change_pct?: number | null
  signals?: string[]
}

// ===== API surface =====

// ===== 以下类型原位于 api 对象之后 =====

// ===== 模拟盘类型 =====
export interface PaperPosition {
  code: string
  name: string
  qty: number
  available_qty: number
  cost_price: number
  last_price: number
  market_value: number
  pnl: number
  pnl_pct: number
}
export interface PaperTrade {
  date: string
  /** 成交时刻 HH:MM:SS。后端 `paper_account` 仅在下单方传了 at_time 时才落这个字段,
   *  历史记录与未接入的路径没有 ⇒ 可选, 前端缺失时显示「—」而不是拿 date 冒充。 */
  time?: string
  side: 'BUY' | 'SELL'
  code: string
  name: string
  price: number
  qty: number
  amount: number
  fee: number
}
export interface PaperSnapshot {
  cash: number
  market_value: number
  total_asset: number
  total_pnl: number
  total_pnl_pct: number
  positions: PaperPosition[]
  recent_trades: PaperTrade[]
}

// ===== 量化模型类型 =====
export interface ModelGenome {
  strategy_id: string
  params: Record<string, unknown>
  holding_days: number
  max_positions: number
  max_exposure_pct: number
  position_sizing: string
  stop_loss: number | null
}
export interface ModelMetrics {
  sharpe: number
  total_return: number
  annual_return: number
  max_drawdown: number
  win_rate: number
  n_trades: number
  dsr: number
  dsr_significant: boolean
  /** DSR **是否真的算过** —— 三态: true=算过 / false=没算过 / null=未知(存量记录,
   *  该字段上线前入库且 dsr=0.0, 三种成因已不可区分)。undefined = 更老的后端还没这个
   *  字段, 与 null 同等对待。**不要**改回"用 dsr 的值去猜"—— 见 DsrBadge 的说明。 */
  dsr_evaluated?: boolean | null
  n_trials: number
  pbo: number | null
  pbo_overfit: boolean | null
}
export interface LiveMetrics {
  has_live: boolean; total_return: number; realized_pnl: number; win_rate: number
  n_trades: number; n_orders: number; max_drawdown: number; positions: number
  total_asset: number; first_trade: string; last_trade: string
  /** 模型列表的**唯一**运行数据源(替代 /api/models/accounts, 那个只覆盖 listed
   *  导致试运行模型没数据)。绝对盈亏与今日交割笔数为此补入。 */
  total_pnl?: number; today_trades?: number
  /** 估值可信度: priced=持仓全部拿到最新价; cost_fallback=部分按成本价顶替(指标偏保守) */
  valuation_status?: 'priced' | 'cost_fallback'
  missing_prices?: string[]
  /** 回撤是按真实逐日权益曲线算的还是按已实现盈亏近似的 —— 别让两者看起来一样可信。
   *  后端取值只有 equity_curve / realized_only 两种(live_metrics.py mdd_source)。 */
  drawdown_source?: 'equity_curve' | 'realized_only'
  equity_days?: number
}

export interface CostCaliber {
  backtest_label: string
  backtest_bp: [number, number]
  live_bp: [number, number]
  roundtrip_gap_bp: number
  hold_days: number
  annual_gap_pp: number
  note: string
}
export interface QuantModel {
  id: string
  name: string
  source: 'seed' | 'evolution' | 'manual' | 'gbdt' | 'nn'
  genome: ModelGenome
  metrics: ModelMetrics
  /** 实盘指标(上架/试运行后真实交割算出; 无实盘=null) */
  live_metrics?: LiveMetrics | null
  /** 成本口径差异标注(口径未知时为 null —— 不猜) */
  cost_caliber?: CostCaliber | null
  /** 该模型能不能算 DSR(日线策略才能; 盘中/外部调仓模型为 false)。缺省按 true 处理(老响应) */
  dsr_applicable?: boolean
  window: { start?: string; end?: string }
  status: 'candidate' | 'running' | 'active' | 'archived'
  bound_to_paper: boolean
  initial_capital: number
  listed: boolean
  listed_at: string
  /** 本轮试运行起点(转入 running 时盖章)。空串 = 该字段上线前就已在 running 的存量模型;
   *  更老的后端响应里可能整个字段都没有 ⇒ 可选。 */
  trial_started_at?: string
  start_date?: string
  note: string
  /** 进化/训练谱系(形状随 source 变: 进化是 base_strategy/generations/population,
   *  GBDT 是 kind/features/trees, NN 是 kind/params_total)。消费方按需窄化。 */
  lineage?: Record<string, unknown>
  created_at: string
  updated_at: string
}

/** `/api/models/accounts` 的一行(仅覆盖**已上架**模型)。
 *  今日盈亏四个字段口径见后端 `equity_snapshot.today_pnl` —— 拿不到数字时是 null 不是 0。 */
export interface ModelAccountItem {
  id: string
  name: string
  source: string
  initial_capital: number
  engine: string
  total_asset: number
  cash: number
  market_value: number
  total_pnl: number
  /** 百分数(后端已 ×100), 前端直接 toFixed 后加 % */
  total_pnl_pct: number
  n_positions: number
  today_trades: number
  n_trades_total: number
  today_pnl: number | null
  today_pnl_pct: number | null
  today_pnl_status: 'ok' | 'no_baseline' | 'cost_fallback_baseline' | 'unpriced'
  today_pnl_base_date: string | null
}

/** `/api/models/{id}/closed_positions` 的一条完整周期(建仓→全部卖出)。
 *  `holding_days` 是**交易日**且可能为 null(历史脏日期算不出) —— 前端显示「—」。 */
export interface ClosedPositionItem {
  code: string
  name?: string
  entry_date: string
  exit_date: string
  exit_time?: string
  holding_days: number | null
  total_buy_amount: number
  total_sell_amount: number
  total_fee: number
  net_pnl: number
  trades?: { date: string; time?: string; side: string; price: number; qty: number; amount: number }[]
}

// ===== 新闻类型 =====
export interface NewsItem {
  id: string
  time: string
  title: string
  content: string
  source: string
  analyzed: boolean
  sentiment: string
  category: string
  codes: string[]
  names: string[]
  reason: string
}

// ===== 龙虎榜类型 =====
export interface LhbItem {
  symbol: string
  name: string
  date: string
  net_amount: number
  buy_amount: number
  sell_amount: number
}
export interface LhbSeat {
  dept: string
  buy: number
  sell: number
  net: number
  tag: string
}

// ===== Pipeline =====
export interface PipelineJob {
  id: string
  status: 'pending' | 'running' | 'cancelling' | 'cancelled' | 'succeeded' | 'failed' | 'interrupted'
  stage: string
  progress: number          // 0-100 整体进度
  stage_pct: number         // 0-100 当前阶段内进度
  log: { ts: string; stage: string; msg: string }[]
  started_at: string | null
  finished_at: string | null
  updated_at?: string | null   // 心跳: 最后进度更新时间(卡死检测)
  duration_s: number | null
  result: {
    universe_size: number
    daily_days: number
    adj_factor_symbols: number
    enriched_days: number
    index_count?: number
    index_daily_rows?: number
    minute_rows: number
    skipped_stages?: string[]
  } | null
  error: string | null
}

export type PipelineJobSummary = Omit<PipelineJob, 'log'>

// ===== Data status =====
interface TableStats {
  rows: number
  earliest_date: string | null
  latest_date: string | null
  symbols_covered: number
  trading_days: number
}

interface InstrumentsStats {
  rows: number
  symbols_covered: number
  latest_as_of: string | null
  named: number
}

export type DataHealthStatus = 'ok' | 'degraded' | 'stale' | 'unavailable'

export interface DataHealthItem {
  key: string
  label: string
  status: DataHealthStatus
  reason: string
  as_of: string | null
  since?: number | null
  detail: Record<string, unknown>
}

export interface OpsNotifyEntry {
  ts: number
  kind: string
  title: string
  result: 'sent' | 'not_configured' | 'failed'
}

export interface OpsNotifyStatus {
  /** null = 读取状态失败, 不等于未配置 */
  configured: boolean | null
  last: OpsNotifyEntry | null
  recent: OpsNotifyEntry[]
  error?: string
}

export interface DataHealth {
  checked_at: string
  overall: DataHealthStatus
  items: DataHealthItem[]
  notifier?: OpsNotifyStatus
}

export interface DataStatus {
  daily: TableStats | null
  enriched: TableStats | null
  index_daily: TableStats | null
  index_enriched: TableStats | null
  index_instruments: InstrumentsStats | null
  etf_daily: TableStats | null
  etf_enriched: TableStats | null
  etf_instruments: InstrumentsStats | null
  minute: TableStats | null
  adj_factor: TableStats | null
  instruments: InstrumentsStats | null
  financials: { rows: number; tables: Record<string, { rows: number; symbols: number }> } | null
  storage: {
    daily_files: number
    daily_size_mb: number
    enriched_files: number
    enriched_size_mb: number
    index_daily_files?: number
    index_daily_size_mb?: number
    index_enriched_files?: number
    index_enriched_size_mb?: number
    index_instruments_files?: number
    index_instruments_size_mb?: number
    etf_daily_files?: number
    etf_daily_size_mb?: number
    etf_enriched_files?: number
    etf_enriched_size_mb?: number
    etf_instruments_files?: number
    etf_instruments_size_mb?: number
    etf_adj_factor_files?: number
    etf_adj_factor_size_mb?: number
    minute_files: number
    minute_size_mb: number
    adj_factor_files: number
    adj_factor_size_mb: number
    instruments_files: number
    instruments_size_mb: number
    financials_files?: number
    financials_size_mb?: number
    ext_data_files?: number
    ext_data_size_mb?: number
    total_size_mb: number
  }
  next_pipeline_run: string | null
  next_instruments_run: string | null
  last_pipeline_run: string | null
  last_instruments_run: string | null
  checked_at: string
}

export interface EnrichedField {
  name: string
  type: string
  desc: string
}

// ===== 扩展数据 =====
export interface ExtDataField {
  name: string
  dtype: string
  label: string
}

export interface PullConfig {
  url: string
  method: string
  headers?: Record<string, string>
  body?: string | null
  response_path: string
  field_map?: Record<string, string>
  schedule_minutes: number
  enabled: boolean
  last_run?: string | null
  last_status?: string | null
  last_message?: string | null
  last_rows?: number | null
  next_run?: string | null
}

export interface ExtDataConfig {
  id: string
  label: string
  mode: 'snapshot' | 'timeseries'
  fields: ExtDataField[]
  description?: string
  symbol_map?: Record<string, string>
  code_map?: Record<string, string>
  created_at: string
  updated_at: string
  latest_sync_date?: string | null
  date_range?: string[] | null
  pull?: PullConfig | null
}

export interface ExtDataRowsResult {
  id: string
  label: string
  mode: 'snapshot' | 'timeseries'
  date: string | null
  total: number
  limit: number
  fields: ExtDataField[]
  rows: Record<string, any>[]
}

export interface AnalysisColumn {
  field: string
  label?: string
  type?: 'string' | 'number' | 'percent' | 'amount' | 'date'
  width?: number | null
  sortable?: boolean
  precision?: number | null
  format?: string | null
  aggregate?: 'count' | 'avg' | 'sum' | 'min' | 'max' | null
  visible?: boolean
}

export interface AnalysisMenu {
  id: string
  label: string
  icon: string
  data_source: string
  template: 'dimension_rank' | 'ranking' | 'table'
  dimension_field?: string | null
  rank_field?: string | null
  group_columns: AnalysisColumn[]
  detail_columns: AnalysisColumn[]
  default_sort?: { field: string; order: 'asc' | 'desc' } | null
  visible: boolean
  order: number
  created_at?: string | null
  updated_at?: string | null
  builtin?: boolean
}

// ===== 阶段2: 模型运行只读接口(backend/app/api/models_runtime.py) =====


export interface RuntimeBenchmark {
  available: boolean; reason: string
  start: string; end: string; trading_days: number | null
  model_return: number | null; market_return: number | null
  excess: number | null
  /** interpretable=可解读; low_exposure=暴露不足超额主要是现金效应;
   *  exposure_unknown=暴露未知; unavailable=基准不可用 */
  excess_status: 'interpretable' | 'low_exposure' | 'exposure_unknown' | 'unavailable'
  market_return_at_exposure: number | null
  exposure_adjusted_excess: number | null
  cash_effect: number | null
  exposure: {
    method: string; avg_exposure: number | null
    approximate: boolean; days_in_market_pct: number | null; reason: string
  }
}

/** 逐日盯市权益(equity_snapshot 落盘), 与 /detail 的 run_curve(已实现盈亏阶梯线)不是一回事 */
export interface RuntimeEquity {
  points: number
  first_date: string; first_total: number | null
  last_date: string; last_total: number | null
  cost_fallback_days: number
  curve: { date: string; total: number }[]
}

export interface RuntimeSummaryItem {
  id: string; name: string; source: string; status: string; listed: boolean
  listed_at: string; created_at: string
  strategy_id: string; model_kind: string; initial_capital: number
  live_metrics: LiveMetrics | null
  benchmark: RuntimeBenchmark
  equity: RuntimeEquity
  follow: { followers: number; source_ok: boolean }
  run: { last_run_date: string; ran_today: boolean; source_ok: boolean }
}

/** 摘要响应。`cached`/`cache_age_seconds`/`as_of` 三个字段一起说明这份是不是实时值 ——
 *  后端有 60s 进程内缓存, 不许让前端以为拿到的永远是最新。 */
export interface RuntimeSummaryResp {
  items: RuntimeSummaryItem[]; count: number
  cached: boolean; cache_age_seconds: number; as_of: string
}

export interface DecisionRecent {
  id?: string; ts: string; code: string; name?: string
  decision: string; reason?: string
  score?: number; threshold?: number; sig_title?: string
  features?: Record<string, number>; thresholds?: Record<string, number>
  rank?: number
}

/** 单模型运行详情。顶层还带 market_regime / as_of / 各 legend(此处不逐一声明)。 */
export interface ModelRuntimeResp extends RuntimeSummaryItem {
  cash: number
  positions: {
    code: string; name?: string; qty: number; available_qty: number
    cost_amount: number; last_price: number; entry_date?: string
  }[]
  exposure_disclosure: Record<string, unknown> | null
  decisions: {
    total: number
    by_decision: Record<string, number>
    skip_reasons: Record<string, number>
    recent: DecisionRecent[]
    audit_wired: boolean; exec_path: string
    audit_writer: string; audit_status: string
  }
  training: Record<string, unknown> | null
  market_regime: Record<string, unknown> | null
  as_of: string
  /** 同期市场逐日曲线(画基准线)。取不到时为 null + market_curve_status 说明原因,
   *  **不给空数组**(空数组会被画成一条贴地的假基准)。 */
  market_curve: { date: string; index: number }[] | null
  market_curve_status: Record<string, unknown> | null
}

export interface ModelTradeItem {
  date: string; time?: string; side: 'BUY' | 'SELL'
  code: string; name?: string
  price: number; qty: number; amount: number; fee: number
  /** 佣金/印花税/过户费/冲击成本。账本没有就是 null, 不补 0。 */
  fee_detail: Record<string, number> | null
  /** 卖出记录才有 */
  realized_pnl: number | null
  source_action_id?: string
}

export interface ModelTradesResp {
  items: ModelTradeItem[]; total: number; limit: number; offset: number
  /** 停牌误卖冲正配对已排除的条数(与 /actions 同一判据) */
  excluded_reversed?: number
  ledger_status?: string
}

export interface LifecycleEvent {
  ts: string; actor: string; action: string
  /** 中文描述, 直接渲染(后端 _describe 生成) */
  description: string
  ok?: boolean
  detail?: Record<string, unknown>
}


export interface ModelLifecycleResp {
  model_id: string
  name: string
  /** 模型自身四个时间戳(注意是嵌套的, 不在顶层) */
  model_timestamps: {
    created_at: string; trial_started_at: string
    listed_at: string; updated_at: string
  }
  events: LifecycleEvent[]
  total: number
  truncated: boolean
  /** 审计账上线日(硬事实) 与 该模型能查到的最早一条记录 */
  audit_ledger_started: string
  audit_since: string | null
  audit_since_status: string
  audit_coverage_note: string
  audit_months: string[]
  model_predates_audit: boolean
  warnings?: string[]
}
