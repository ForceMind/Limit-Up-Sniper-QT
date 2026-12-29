// 聚合出口(P4-3): 调用点 `import { api } from '@/lib/api'` 零改动。
//
// ⚠️ 各域对象展开合并 —— 方法名全局必须唯一(重名会静默覆盖),
// scripts/check_api_split.mjs 的重名棘轮在 build 前盯住。
import { systemApi } from './system'
import { marketdataApi } from './marketdata'
import { screenerApi } from './screener'
import { backtestApi } from './backtest'
import { dataopsApi } from './dataops'
import { financialsApi } from './financials'
import { analysisApi } from './analysis'
import { strategyApi } from './strategy'
import { paperApi } from './paper'
import { modelsApi } from './models'
import { newsApi } from './news'
import { lhbApi } from './lhb'
import { qtadminApi } from './qtadmin'

export { ApiError } from './core'
export * from './types'

export const api = {
  ...systemApi,
  ...marketdataApi,
  ...screenerApi,
  ...backtestApi,
  ...dataopsApi,
  ...financialsApi,
  ...analysisApi,
  ...strategyApi,
  ...paperApi,
  ...modelsApi,
  ...newsApi,
  ...lhbApi,
  ...qtadminApi,
}
