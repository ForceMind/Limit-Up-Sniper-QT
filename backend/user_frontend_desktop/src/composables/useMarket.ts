import { onMounted, ref, shallowRef } from 'vue'
import { apiGet, errText } from '@/api/client'
import type {
  BreadthResp,
  DivergenceResp,
  HotStocksResp,
  LadderResp,
  LhbResp,
  MarketListsResp,
  RotationResp,
  SectorsResp,
  StubMark,
} from '@/api/types'

/** 单个面板的取数结果 —— 失败**逐面板**表达, 不让一个接口挂掉把整页变成空白。 */
export type Res<T> = { ok: true; data: T } | { ok: false; err: string; pending?: boolean }

async function settle<T>(p: Promise<T>): Promise<Res<T>> {
  try {
    return { ok: true, data: await p }
  } catch (e) {
    return { ok: false, err: errText(e) }
  }
}

export interface MarketBundle {
  /** 开发桩来源标记(真后端不发) —— 从任一成功响应里捡出来给横幅用 */
  stub: StubMark | null
  breadth: Res<BreadthResp>
  ladder: Res<LadderResp>
  lhb: Res<LhbResp>
  lists: Res<MarketListsResp>
  rotation: Res<RotationResp>
  industry: Res<SectorsResp>
  concept: Res<SectorsResp>
  divergence: Res<DivergenceResp>
  hot: Res<HotStocksResp>
}


const FRESH_WINDOW_MS = 60_000
let lastLoadedAt = 0

type ResKey = Exclude<keyof MarketBundle, 'stub'>

const pending = <T,>(): Res<T> => ({ ok: false, err: '', pending: true })
const data = shallowRef<MarketBundle | null>(null)
const loading = ref(false)
const error = ref('')   // 失败逐面板表达(Res.err), 整体不会抛; 保留这个口是为与其它取数状态同形
let seq = 0

/**
 * 逐面板先到先填: 9 个请求并发, 哪个先回哪个先渲染, 不再等最慢的(ladder/market_lists 未纳入 SWR, 比其余慢约 1s)。
 * 首次先放全部"加载中"占位; 60s 后再进入页面刷新时保留旧值(不闪白), 逐个覆盖。seq 防旧请求覆盖新结果。
 */
async function load() {
  const my = ++seq
  loading.value = true
  if (data.value === null) {
    data.value = {
      stub: null, breadth: pending(), ladder: pending(), lhb: pending(), lists: pending(), rotation: pending(),
      industry: pending(), concept: pending(), divergence: pending(), hot: pending(),
    }
  }
  const fill = <K extends ResKey>(key: K, p: Promise<unknown>) =>
    settle(p).then((r) => {
      if (my !== seq || data.value === null) return
      const found = r.ok ? (r.data as { _stub?: StubMark })._stub : undefined
      data.value = { ...data.value, [key]: r as MarketBundle[K], stub: data.value.stub ?? found ?? null }
    })
  await Promise.all([
    fill('breadth', apiGet<BreadthResp>('/api/quant/breadth', { days: 60 })),
    fill('ladder', apiGet<LadderResp>('/api/quant/ladder', { direction: 'up' })),
    fill('lhb', apiGet<LhbResp>('/api/quant/lhb')),
    fill('lists', apiGet<MarketListsResp>('/api/quant/market_lists')),
    fill('rotation', apiGet<RotationResp>('/api/quant/rotation')),
    fill('industry', apiGet<SectorsResp>('/api/quant/sectors', { kind: 'industry' })),
    fill('concept', apiGet<SectorsResp>('/api/quant/sectors', { kind: 'concept' })),
    fill('divergence', apiGet<DivergenceResp>('/api/quant/divergence', { days: 5 })),
    fill('hot', apiGet<HotStocksResp>('/api/quant/hot_stocks', { days: 3 })),
  ])
  if (my === seq) loading.value = false
}
const marketState = { data, loading, error, load }


export function ensureMarketLoaded() {
  const now = Date.now()
  if (now - lastLoadedAt < FRESH_WINDOW_MS) return
  lastLoadedAt = now
  void marketState.load()
}

export function useMarket() {
  onMounted(ensureMarketLoaded)
  return marketState
}
