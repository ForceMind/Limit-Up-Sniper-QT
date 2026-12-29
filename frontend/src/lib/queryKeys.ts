/**
 * 集中管理所有 React Query key。
 *
 * - 新增查询只需在此加一行，所有消费方自动引用。
 * - SSE invalidation 基于 SSE_INVALIDATE_PREFIXES 列表，新增 key 无需改 useQuoteStream。
 */

// ===== Query Key 工厂 =====

export const QK = {
  // 全局 / 共享 (Layout 预取)
  capabilities:   ['capabilities'] as const,
  settings:       ['settings'] as const,
  endpoints:      ['endpoints'] as const,
  version:        ['version'] as const,
  preferences:    ['preferences'] as const,
  quoteStatus:    ['quote-status'] as const,
  quoteInterval:  ['quote-interval'] as const,
  overviewMarket: (asOf?: string) => ['overview-market', asOf ?? 'latest'] as const,
  indexQuotes:    ['index-quotes'] as const,
  indexList:      ['index-list'] as const,
  fundList:       ['fund-list'] as const,

  // Watchlist
  watchlist:            ['watchlist'] as const,
  watchlistQuotes:      ['watchlist-quotes'] as const,
  watchlistEnriched:    (ext?: string) => ['watchlist-enriched', ext] as const,
  watchlistKlineBatch:  (symbols: string) => ['watchlist-kline-batch', symbols] as const,
  instrumentSearch:     (q: string) => ['instrument-search', q] as const,

  // Screener
  screener:             ['screener'] as const,
  screenerStrategies:   ['screener-strategies'] as const,
  screenerCached:       (ext?: string) => ['screener-cached', ext] as const,
  screenerKlineBatch:   (symbols: string) => ['screener-kline-batch', symbols] as const,
  marketSnapshot:       ['market-snapshot'] as const,
  limitLadder:          (asOf?: string) => ['limit-ladder', asOf] as const,

  // Backtest
  backtestStatus:       ['backtest-status'] as const,

  // Data / Pipeline
  dataStatus:           ['data-status'] as const,
  dataHealth:           ['data-health'] as const,
  pipelineJobs:         ['pipeline-jobs'] as const,
  pipelineJob:          (id: string) => ['pipeline-job', id] as const,
  extData:              ['ext-data'] as const,
  extDataRows:          (id: string, date?: string, limit?: number, columns?: string) => ['ext-data-rows', id, date, limit, columns] as const,
  analysisMenus:        ['analysis-menus'] as const,
  analysisMenu:         (id: string) => ['analysis-menu', id] as const,

  // Kline
  kline:                (symbol: string, start: string, end: string, extColumns?: string) =>
                           ['kline', symbol, start, end, extColumns ?? ''] as const,
  stockLevels:          (symbol: string, days?: number) => ['stock-levels', symbol, days ?? 120] as const,
  klineMinute:          (symbol: string, date: string) =>
                             ['kline-minute', symbol, date] as const,
  indexDaily:           (symbol: string, start: string, end: string) =>
                           ['index-daily', symbol, start, end] as const,
  indexMinute:          (symbol: string, date: string) =>
                           ['index-minute', symbol, date] as const,
  fundDaily:            (symbol: string, start: string, end: string) =>
                           ['fund-daily', symbol, start, end] as const,
  fundMinute:           (symbol: string, date: string) =>
                           ['fund-minute', symbol, date] as const,

  // Schema
  extDataSchemaAll:     ['ext-data-schema-all'] as const,
  tableSchema:          (table: string) => ['table-schema', table] as const,

  // Custom Signals
  customSignals:        ['custom-signals'] as const,
  customSignalsOptions: ['custom-signals-options'] as const,

  // Monitor (监控规则 + 触发记录)
  monitorRules:         ['monitor-rules'] as const,
  monitorRuleOptions:   ['monitor-rule-options'] as const,
  alerts:               (source?: string) => ['alerts', source ?? ''] as const,


  // 列表页的缓存, 字面量写歪一个字就变成两份缓存 —— 集中到这里)
  models:               ['models'] as const,
  modelOne:             (id: string) => ['model', id] as const,
  modelDetail:          (id: string) => ['model-detail', id] as const,
  modelAccount:         (id: string) => ['model-account', id] as const,
  modelActions:         (id: string, limit: number) => ['model-actions', id, limit] as const,
  modelClosed:          (id: string) => ['model-closed', id] as const,
  modelReflections:     (id: string) => ['model-refl', id] as const,
  modelAccounts:        ['model-accounts'] as const,
  /** 阶段2 运行摘要(列表页迷你图/超额)。后端 60s 缓存, 前端 staleTime 同量级即可。 */
  modelsRuntimeSummary: ['models-runtime-summary'] as const,
  modelRuntime:         (id: string) => ['model-runtime', id] as const,
  /** 同一个 `/runtime` 接口的**轻量**取法(equity_points=1&decisions=0, 只要持仓的
   *  建仓日)。必须与 modelRuntime 分成两个 key —— 那个被业绩/决策页签按
   *  equity_points=400 占着, 共用一个 key 会让先落地的那份把另一份的参数吃掉
   *  (先进持仓页再进业绩页, 净值曲线就只剩 1 个点)。 */
  modelRuntimeLite:     (id: string) => ['model-runtime-lite', id] as const,
  modelTrades:          (id: string, k: string) => ['model-trades', id, k] as const,
  modelLifecycle:       (id: string) => ['model-lifecycle', id] as const,
  evolveRuns:           ['evolve-runs'] as const,
  evolveRun:            (id: string) => ['evolve-run', id] as const,
  paperAccount:         ['paperAccount'] as const,
  marketGate:           ['market-gate'] as const,

  // AI 大盘复盘
  reviewReports:        ['review-reports'] as const,

  // 概念涨幅轮动矩阵
  rpsRotation:          (days: number) => ['rps-rotation', days] as const,
  rpsRotationStages:    (days: number) => ['rps-rotation-stages', days] as const,
} as const

// ===== SSE 应该 invalidate 的 key 前缀列表 =====
// 新增需要 SSE 推送的查询，只需在此加一行

export const SSE_INVALIDATE_PREFIXES = [
  'watchlist',
  'quote-status',
  'index-quotes',
  'overview-market',
  'limit-ladder',
  'screener',

  // refetchInterval, 于是只能手动刷页才看得到新决策。决策频率由模型决定。
  'dec-flow',
  'dec-daily',
] as const
