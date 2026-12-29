// models 域(P4-3 拆分自 lib/api.ts, 方法体逐字未动)
import { request } from './core'
import type {
  ClosedPositionItem,
  ModelAccountItem,
  ModelLifecycleResp,
  ModelRuntimeResp,
  ModelTradesResp,
  PaperSnapshot,
  QuantModel,
  RuntimeSummaryResp,
} from './types'

export const modelsApi = {
  // ===== 量化模型 =====
  modelDuplicate: (id: string, payload: { start_date: string; name?: string } | { start_dates: string[]; name?: string }) =>
    request<{ id: string } | { created: number; copies: { id: string }[] }>(
      `/api/models/${encodeURIComponent(id)}/duplicate`, { method: 'POST', body: JSON.stringify(payload) }),
  /** 模型列表 */
  models: (status = '') =>
    request<{ models: QuantModel[]; market_holidays?: string[] }>(`/api/models${status ? `?status=${status}` : ''}`),
  /** 进化训练(遗传搜索,把最优候选写入模型库) */
  evolveRuns: () =>
    request<{ items: { run_id: string; status: string; started_at: string; finished_at: string; params: Record<string, unknown>; best_sharpe: number | null; gens_done: number }[] }>('/api/models/evolve_runs'),
  evolveRunDetail: (id: string) =>
    request<{ run_id: string; status: string; params: Record<string, unknown>; error?: string;
      generations_curve: { generation: number; generations: number; best_sharpe: number; avg_sharpe: number; best_trades: number; progress_pct: number }[];
      result: { summary: Record<string, unknown>; created: { id: string; name: string; sharpe: number }[] } | null }>(`/api/models/evolve_runs/${id}`),
  modelsEvolve: (opts: { days?: number; generations?: number; population?: number; keep_top?: number; initial_capital?: number; pool?: string[] } = {}) => {
    const q = new URLSearchParams()
    if (opts.days) q.set('days', String(opts.days))
    if (opts.generations) q.set('generations', String(opts.generations))
    if (opts.population) q.set('population', String(opts.population))
    if (opts.keep_top) q.set('keep_top', String(opts.keep_top))
    return request<{ status: string; run_id: string; note: string }>(`/api/models/evolve?${q}`, {
      method: 'POST',
      body: JSON.stringify({ initial_capital: opts.initial_capital, pool: opts.pool }),
    })
  },
  /** 用真实回测评估模型(写回 sharpe/收益/回撤/DSR) */
  modelBacktest: (id: string, days = 365) =>
    request<QuantModel>(`/api/models/${id}/backtest?days=${days}`, { method: 'POST' }),
  /** 设为 active/archived/candidate */
  modelSetStatus: (id: string, status: 'running' | 'active' | 'archived' | 'candidate') =>
    request<QuantModel>(`/api/models/${id}/status`, { method: 'POST', body: JSON.stringify({ status }) }),
  /** 上架/下架模型(可同时设置资金规模) */
  modelSetListed: (id: string, listed: boolean, initial_capital?: number) =>
    request<QuantModel>(`/api/models/${id}/list`, {
      method: 'POST',
      body: JSON.stringify(initial_capital != null ? { listed, initial_capital } : { listed }),
    }),
  /** 单个模型 —— 后端只返回 `to_json()`, **没有** live_metrics(运行指标在列表接口上) */
  modelGet: (id: string) => request<QuantModel>(`/api/models/${id}`),
  /** 上架模型交易总览(交易页「模型交易」与模型库合计条的数据源) */
  modelAccounts: () => request<{ items: ModelAccountItem[]; count: number }>('/api/models/accounts'),
  /** 已清仓周期(建仓→全部卖出), 与用户端同一套 position_lifecycle 聚合 */
  modelClosedPositions: (id: string) =>
    request<{ model_id: string; items: ClosedPositionItem[]; total: number }>(
      `/api/models/${id}/closed_positions`),
  /** 模型运行账户快照(交割单) */
  modelAccount: (id: string) =>
    request<PaperSnapshot & { initial_capital: number; listed: boolean }>(`/api/models/${id}/account`),
  /** 模型详情: 参数+进化谱系+回测曲线+运行收益曲线+交割单 */
  modelReflections: (id: string) =>
    request<{ items: { ts: string; trades: number; wins: number; losses: number; win_rate: number; avg_pnl_pct: number; lessons: string[] }[] }>(`/api/models/${id}/reflections`),
  modelDetail: (id: string) =>
    request<{
      genome: { strategy_id: string; params: Record<string, unknown>; holding_days: number; max_positions: number; stop_loss: number | null }
      source: string; initial_capital: number
      metrics: { sharpe: number; total_return: number; max_drawdown: number; win_rate: number; n_trades: number; dsr: number; n_trials: number }
      lineage: { base_strategy_name?: string; generations?: number; population?: number; iterations?: number; capital_tier?: number }
      backtest_curve: { date: string; equity: number }[]
      run_curve: { date: string; equity: number }[]
      window: { start?: string; end?: string }
    }>(`/api/models/${id}/detail`),
  /** 手动触发所有上架模型跑一日运作 */
  modelsRunDaily: () =>
    request<{ ran: number; results: unknown[] }>('/api/models/run_daily', { method: 'POST' }),
  /** 一键导入旧平台训练的模型(内置包, 幂等) */
  modelsCleanup: () =>
    request<{ status: string; removed: number; names: string[] }>('/api/models/cleanup', { method: 'POST' }),
  /** 从文件导入模型: 原生备份(本地备份快照或导出的模型包)或旧平台包,
   *  后端自动识别格式。默认跳过库里已存在的 id(不覆盖正在跑的模型), overwrite=true 才覆盖。 */
  modelsImport: (payload: Record<string, unknown>) =>
    request<{ status: string; format: string; imported: number; skipped?: number; failed?: number; items: string[] }>(
      '/api/models/import', { method: 'POST', body: JSON.stringify(payload) }),
  // ===== 阶段2: 运行只读接口(models_runtime.py) =====
  /** 单模型运行详情: 逐日盯市权益 + 同期市场基准 + 决策统计与最近决策 + 持仓。
   *  与 modelDetail 的区别: 那个的 run_curve 是已实现盈亏阶梯线, 这个是真实盯市权益。 */
  modelRuntime: (id: string, opts: { equity_points?: number; decisions?: number } = {}) => {
    const q = new URLSearchParams()
    if (opts.equity_points != null) q.set('equity_points', String(opts.equity_points))
    if (opts.decisions != null) q.set('decisions', String(opts.decisions))
    const qs = q.toString()
    return request<ModelRuntimeResp>(`/api/models/${id}/runtime${qs ? `?${qs}` : ''}`)
  },
  /** 全部模型的运行摘要(列表页迷你图与超额列)。后端有 60s 缓存, 响应自带
   *  cached/cache_age_seconds/as_of —— 要最新值传 fresh=true 旁路。 */
  modelsRuntimeSummary: (opts: { listed_only?: boolean; equity_points?: number; fresh?: boolean } = {}) => {
    const q = new URLSearchParams()
    if (opts.listed_only) q.set('listed_only', 'true')
    if (opts.equity_points != null) q.set('equity_points', String(opts.equity_points))
    if (opts.fresh) q.set('fresh', '1')
    const qs = q.toString()
    return request<RuntimeSummaryResp>(`/api/models/runtime_summary${qs ? `?${qs}` : ''}`)
  },
  /** 成交流水(分页 + 费用拆分 + 已实现盈亏)。冲正配对已由后端排除, 与 /actions 同判据。 */
  modelTrades: (id: string, opts: { limit?: number; offset?: number; side?: string; month?: string } = {}) => {
    const q = new URLSearchParams()
    if (opts.limit != null) q.set('limit', String(opts.limit))
    if (opts.offset != null) q.set('offset', String(opts.offset))
    if (opts.side) q.set('side', opts.side)
    if (opts.month) q.set('month', opts.month)
    const qs = q.toString()
    return request<ModelTradesResp>(`/api/models/${id}/trades${qs ? `?${qs}` : ''}`)
  },

  modelLifecycle: (id: string, limit?: number) =>
    request<ModelLifecycleResp>(`/api/models/${id}/lifecycle${limit != null ? `?limit=${limit}` : ''}`),
  /** 批量永久删除「已归档且未上架」的模型; 服务端逐个重新核对状态, 不符合的跳过并说明原因 */
  modelsPurgeArchived: (ids: string[]) =>
    request<{
      status: string; deleted: number; skipped: number
      deleted_models: { id: string; name: string }[]
      skipped_models: { id: string; name?: string; reason: string }[]
    }>('/api/models/purge_archived', { method: 'POST', body: JSON.stringify({ ids }) }),
  /** 删除模型 */
  modelDelete: (id: string) =>
    request<{ status: string; deleted: string }>(`/api/models/${id}`, { method: 'DELETE' }),
}
