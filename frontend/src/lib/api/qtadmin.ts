import { request } from './core'

export const qtadminApi = {
  marketGate: <T>() => request<T>('/api/qtadmin/market_gate'),

  universe: <T>() => request<T>('/api/qtadmin/universe'),
  universeSave: <T>(config: unknown, confirm: boolean) =>
    request<T>('/api/qtadmin/universe', {
      method: 'POST', body: JSON.stringify({ config, confirm }),
    }),

  nnNetworks: <T>() => request<T>('/api/qtadmin/nn_networks'),
  nnLiveScoresDays: <T>(networkId: string) =>
    request<T>(`/api/qtadmin/nn_live_scores_days?network_id=${networkId}`),
  nnLiveScoresTimeline: <T>(networkId: string, topN: number, date?: string) =>
    request<T>(`/api/qtadmin/nn_live_scores_timeline?network_id=${networkId}&top_n=${topN}${date ? `&date=${date}` : ''}`),
  nnLiveNeuronsTimeline: <T>(networkId: string, date?: string) =>
    request<T>(`/api/qtadmin/nn_live_neurons_timeline?network_id=${networkId}${date ? `&date=${date}` : ''}`),
  nnSymbolDailyHistory: <T>(networkId: string, symbol: string, days: number) =>
    request<T>(`/api/qtadmin/nn_symbol_daily_history?network_id=${networkId}&symbol=${symbol}&days=${days}`),

  systemLogs: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/system_logs?${params}`),

  decisions: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/decisions?${params}`),
  decisionsDaily: <T>(days = 30) => request<T>(`/api/qtadmin/decisions/daily?days=${days}`),
  decisionExplain: <T>(recId: string) => request<T>(`/api/qtadmin/decision_explain?rec_id=${recId}`),
  decisionModels: <T>() => request<T>('/api/qtadmin/decision_models'),
  decisionDates: <T>(modelId: string) => request<T>(`/api/qtadmin/decision_dates?model_id=${modelId}`),
  nnNeurons: <T>(date?: string) => request<T>(`/api/qtadmin/nn_neurons${date ? `?date=${date}` : ''}`),
  nnNeuronsDates: <T>() => request<T>('/api/qtadmin/nn_neurons_dates'),
  nnDailyHistory: <T>() => request<T>('/api/qtadmin/nn_daily_history'),
  modelStructure: <T>(modelId: string) => request<T>(`/api/qtadmin/model_structure?model_id=${modelId}`),
  nnDailyScoresDates: <T>(modelId: string) => request<T>(`/api/qtadmin/nn_daily_scores_dates?model_id=${modelId}`),
  nnDailyScores: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/nn_daily_scores?${params}`),

  loopAudit: <T>() => request<T>('/api/qtadmin/loop_audit'),

  riskRejections: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/risk_rejections?${params}`),
  cashFlow: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/cash_flow?${params}`),

  aiAudit: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/ai_audit?${params}`),
  aiCache: <T>(limit = 100) => request<T>(`/api/qtadmin/ai_cache?limit=${limit}`),
  aiCacheDetail: <T>(key: string) => request<T>(`/api/qtadmin/ai_cache/${key}`),
  aiCacheDelete: (key: string) => request<void>(`/api/qtadmin/ai_cache/${key}`, { method: 'DELETE' }),
  aiCacheClear: () => request<void>('/api/qtadmin/ai_cache/clear', { method: 'POST' }),
  aiCostSettings: <T>() => request<T>('/api/qtadmin/ai_cost_settings'),
  aiCostSettingsSave: (values: unknown) =>
    request<void>('/api/qtadmin/ai_cost_settings', { method: 'POST', body: JSON.stringify({ values }) }),
  aiBudget: <T>() => request<T>('/api/qtadmin/ai_budget'),
  aiPricing: <T>() => request<T>('/api/qtadmin/ai_pricing'),
  aiPricingSave: (models: unknown) =>
    request<void>('/api/qtadmin/ai_pricing', { method: 'POST', body: JSON.stringify({ models }) }),

  qtUsers: <T>() => request<T>('/api/qtadmin/users'),
  accessLog: <T>(params: URLSearchParams) => request<T>(`/api/qtadmin/access_log?${params}`),
  bannedIps: <T>() => request<T>('/api/qtadmin/banned_ips'),
  banUser: (username: string, banned: boolean) =>
    request<unknown>(`/api/qtadmin/users/${encodeURIComponent(username)}/ban`, {
      method: 'POST', body: JSON.stringify({ banned }),
    }),
  /** 手动封禁 IP(反扫描是自动的; 这个是管理员手动出手, 见 qtadmin.py ip_ban)。
   *  hours=0 = 永久, 与后端约定一致。 */
  banIp: (ip: string, reason: string, hours: number) =>
    request<{ status: string; ip: string; until?: number }>('/api/qtadmin/ip_ban', {
      method: 'POST', body: JSON.stringify({ ip, reason, hours }),
    }),
  unbanIp: (ip: string) =>
    request<unknown>('/api/qtadmin/ip_unban', { method: 'POST', body: JSON.stringify({ ip }) }),
  resetUserPassword: <T>(username: string, newPassword?: string) =>
    request<T>(`/api/qtadmin/users/${encodeURIComponent(username)}/reset_password`, {
      method: 'POST', body: JSON.stringify(newPassword ? { new_password: newPassword } : {}),
    }),
}
