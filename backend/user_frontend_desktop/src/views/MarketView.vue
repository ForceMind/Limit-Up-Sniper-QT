<script setup lang="ts">
/**
 * 市场(方案 §3.5, 本次投入最大的板块): 仪表盘式多面板同屏并陈, 不是纵向滚 9 屏。
 *
 * 阶段0 把 9 个数据源接上、面板按 design_reference.html 的网格排好, 图表位先用参考
 * 文件已有的 CSS 条形顶着。阶段2 落掉了那四件欠账:
 *   - 涨跌分布  → DistributionChart.vue(echarts 横向柱状图)
 *   - 连板梯队  → LadderPanel.vue(横向按连板数分组; 顺带修掉阶段0 读错的字段名)
 *   - 龙虎榜    → LhbPanel.vue(点行**行内**展开席位)
 *   - AI复盘 / 游资画像 → 弹层, 入口在龙虎榜面板头
 * 面板的栅格与配色没动, 仍以 design_reference.html 为唯一真源。
 */
import { computed, reactive } from 'vue'
import { apiGet, errText } from '@/api/client'
import type { MarketListRow, SectorDetailResp, SectorDetailState } from '@/api/types'
import DistributionChart from '@/components/DistributionChart.vue'
import LadderPanel from '@/components/LadderPanel.vue'
import LhbPanel from '@/components/LhbPanel.vue'
import SectorDetailModal from '@/components/SectorDetailModal.vue'
import DegradedBanner from '@/components/DegradedBanner.vue'
import StateLine from '@/components/StateLine.vue'
import StubBanner from '@/components/StubBanner.vue'
import { useDateLookback } from '@/composables/useDate'
import { useDiagnose } from '@/composables/useDiagnose'
import { useMarket } from '@/composables/useMarket'
import { useSnapshot } from '@/composables/useSnapshot'
import { DASH, compactMoney, num, pct, pctPlain, int, tone } from '@/utils/format'
import { degradedReason } from '@/utils/degraded'
import { regimeLabel } from '@/utils/labels'
import { signalEmptyText } from '@/utils/signals'

const { data: mk, loading, error } = useMarket()
// snapError 与 snap 不互斥: 刷新失败时 useAsync 保留上一轮数据, 两者同时非空。
// 旧数据照常显示, 错误另起一行说出来 —— 不让"取数失败"看着像"今天没有数据"。
const { data: snap, error: snapErrorRaw } = useSnapshot()
/** 本页同时有盘面快照与 9 个行情源两路取数, 报错要说清是哪一路 */
const snapError = computed(() => (snapErrorRaw.value ? `盘面快照 ${snapErrorRaw.value}` : ''))
const { openDiagnose } = useDiagnose()
// 市场页 9 个数据源(useMarket.ts)一个都不接受 as_of, 是接口本身的限制(不是这里
// 漏接了参数) —— 选了历史日期时如实说"这页看不了历史", 不悄悄把当前值当成那天的。
const { isHistoryView } = useDateLookback()

const breadth = computed(() => snap.value?.market_breadth)
const sentiment = computed(() => snap.value?.market_sentiment)
const sched = computed(() => snap.value?.jobs?.scheduler)
const recs = computed(() => snap.value?.recommendations)

const regime = computed(() => (mk.value?.breadth.ok ? mk.value.breadth.data.regime : null))
const lists = computed(() => (mk.value?.lists.ok ? mk.value.lists.data : null))

const distribution = computed(() => lists.value?.distribution ?? [])
/** 计数合计为零时显示行情分布空态。 */
const distTotal = computed(() => distribution.value.reduce((s, d) => s + (d.count || 0), 0))


const signalEmpty = computed(() => signalEmptyText(recs.value, sched.value, isHistoryView.value))
/** 盘中信号取数失败(快照 degraded_blocks): 不能说"今日暂无达标信号" */
const recsError = computed(() => degradedReason(snap.value, 'recommendations'))   // 原因本身已点名是盘中信号

type ListKey = 'top_gainers' | 'top_losers' | 'turnover_leaders' | 'active_leaders'
const LIST_PANELS: Array<{ key: ListKey; title: string; cls: string; meta: string }> = [
  { key: 'top_gainers', title: '涨幅榜', cls: 'bull', meta: '涨跌幅' },
  { key: 'top_losers', title: '跌幅榜', cls: 'bear', meta: '涨跌幅' },
  { key: 'turnover_leaders', title: '成交额榜', cls: '', meta: '成交额' },
  { key: 'active_leaders', title: '活跃换手', cls: '', meta: '换手率' },
]

/** change_pct 使用小数，turnover_rate 使用百分点。 */
function listVal(key: ListKey, r: MarketListRow): string {
  if (key === 'turnover_leaders') return compactMoney(r.amount)
  if (key === 'active_leaders') return pctPlain(r.turnover_rate)
  return typeof r.change_pct === 'number' ? pct(r.change_pct * 100) : DASH
}
function listTone(key: ListKey, r: MarketListRow): '' | 'bull' | 'bear' {
  return key === 'top_gainers' || key === 'top_losers' ? tone(r.change_pct) : ''
}

/** 资金吸筹/出货的平均成交额, 后端已换算成亿(divergence.py 里除过 1e8), 这里只补单位。 */
function yi(v: unknown): string {
  return typeof v === 'number' && Number.isFinite(v) ? num(v) + '亿' : DASH
}

/**
 * 板块下钻(行业/概念涨幅榜点行 → 成分股弹层, 展示在 SectorDetailModal.vue)。
 *
 * 请求代际: 每次打开都 +1, 响应回来先核对代际再写状态 —— 先点的慢板块即使后回来,
 * 也不会盖掉后点的板块已经显示的内容(同 useDiagnose.ts 的 gen 写法)。
 */
const sectorDrill = reactive<SectorDetailState>({
  open: false,
  kind: 'industry',
  sector: '',
  loading: false,
  error: '',
  available: true,
  hint: '',
  count: null,
  stocks: [],
})
let sectorGen = 0

async function openSectorDetail(kind: 'industry' | 'concept', sector: string): Promise<void> {
  const my = ++sectorGen
  sectorDrill.open = true
  sectorDrill.kind = kind
  sectorDrill.sector = sector
  sectorDrill.loading = true
  sectorDrill.error = ''
  sectorDrill.available = true
  sectorDrill.hint = ''
  sectorDrill.count = null
  sectorDrill.stocks = []
  try {
    const r = await apiGet<SectorDetailResp>('/api/quant/sector_detail', { kind, sector })
    if (my !== sectorGen) return
    sectorDrill.available = r.available !== false
    sectorDrill.hint = r.hint ?? ''
    sectorDrill.count = typeof r.count === 'number' ? r.count : null
    sectorDrill.stocks = r.stocks ?? []
  } catch (e) {
    if (my !== sectorGen) return
    sectorDrill.error = errText(e)
  } finally {
    if (my === sectorGen) sectorDrill.loading = false
  }
}
</script>

<template>
  <div class="main-inner">
    <StubBanner :mark="mk?.stub" />
    <DegradedBanner :snap="snap" :blocks="['market_sentiment', 'market_breadth', 'recommendations', 'jobs']" />
    <div v-if="isHistoryView" class="stub-banner">
      <b>历史日期</b>
      <span>
        市场页的行情/龙虎榜/排行榜等 9 个数据源均不支持按日期回放, 下面显示的仍是当前值,
        不是所选日期那天的数据。
      </span>
    </div>

    <div class="section-label">
      <h2>今日盘面</h2>
      <span class="n">market_breadth · market_sentiment · {{ breadth?.as_of || snap?.as_of || '—' }}</span>
    </div>

    <div class="kpi-row">
      <div class="kpi-tile">
        <div class="lb">上涨</div>
        <div class="v num bull">{{ int(breadth?.advance) }}</div>
      </div>
      <div class="kpi-tile">
        <div class="lb">下跌</div>
        <div class="v num bear">{{ int(breadth?.decline) }}</div>
      </div>
      <div class="kpi-tile">
        <div class="lb">涨停</div>
        <div class="v num bull">{{ int(breadth?.limit_up) }}</div>
      </div>
      <div class="kpi-tile">
        <div class="lb">跌停</div>
        <div class="v num bear">{{ int(breadth?.limit_down) }}</div>
      </div>
      <div class="kpi-tile">
        <div class="lb">强度</div>
        <div class="v num">{{ breadth?.strength != null ? breadth.strength + '%' : '—' }}</div>
      </div>
      <div class="kpi-tile">
        <div class="lb">市场情绪</div>
        <div class="v">
          {{ sentiment?.label || '—' }}<small v-if="sentiment?.score != null" class="faint">{{ int(sentiment.score) }}</small>
        </div>
      </div>
      <div class="kpi-tile">
        <div class="lb">数据来源</div>
        <div class="v" style="font-size: 13px">
          {{ breadth?.source === 'realtime' ? '盘中实时' : breadth?.source === 'daily' ? '日线' : '—' }}
          <small v-if="breadth?.data_stale" class="faint">(已过期)</small>
        </div>
      </div>
    </div>
    <!-- 盘面快照(上面 7 块 KPI 与下方"盘中信号"的数据源)取数失败: 单独报出来。
         KPI 取不到的格子仍显示「—」, 有上一轮旧数据时旧数据照常显示。 -->
    <StateLine :error="snapError" />

    <StateLine :loading="loading && !mk" :error="error" />

    <template v-if="mk">
      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>市场环境</h3>
            <span class="tag">{{ regime?.regime ? regimeLabel(regime.regime) : '—' }}</span>
            <span class="meta">breadth regime</span>
          </div>
          <div class="panel-body">
            <div v-if="mk.breadth.ok" class="metric-grid">
              <div class="metric-tile">
                <div class="lb">5日涨跌中位</div>
                <div class="v num" :class="tone(regime?.median_chg_5d)">{{ pct(regime?.median_chg_5d) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">5日涨跌比</div>
                <div class="v num">{{ num(regime?.up_down_ratio_5d) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">样本天数</div>
                <div class="v num">{{ mk.breadth.data.series.length }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">最新日</div>
                <div class="v num" style="font-size: 13px">
                  {{ mk.breadth.data.series.at(-1)?.date || '—' }}
                </div>
              </div>
            </div>
            <StateLine v-else :loading="!mk.breadth.ok && mk.breadth.pending" :error="mk.breadth.err" />
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3>⚡ 行业排名变化</h3>
            <span class="meta">
              {{ mk.rotation.ok ? `${mk.rotation.data.prev_date || '—'} → ${mk.rotation.data.as_of || '—'}` : '' }}
            </span>
          </div>
          <div class="panel-body">
            <template v-if="mk.rotation.ok && mk.rotation.data.available">
              <div class="grid-2">
                <div>
                  <div class="flow-col-title bull">▲ 涨幅排名上升</div>
                  <div class="rank-list">
                    <div v-for="r in mk.rotation.data.inflow ?? []" :key="r.industry" class="flow-row">
                      <span class="rank-name">
                        {{ r.industry }}
                        <span class="flow-rank">#{{ r.rank_today }}</span>
                      </span>
                      <span class="rank-val" :class="tone(r.chg_today)">{{ pct(r.chg_today) }}</span>
                    </div>
                  </div>
                </div>
                <div>
                  <div class="flow-col-title bear">▼ 涨幅排名下降</div>
                  <div class="rank-list">
                    <div v-for="r in mk.rotation.data.outflow ?? []" :key="r.industry" class="flow-row">
                      <span class="rank-name">
                        {{ r.industry }}
                        <span class="flow-rank">#{{ r.rank_today }}</span>
                      </span>
                      <span class="rank-val" :class="tone(r.chg_today)">{{ pct(r.chg_today) }}</span>
                    </div>
                  </div>
                </div>
              </div>
            </template>
            <StateLine
              v-else
              :loading="!mk.rotation.ok && mk.rotation.pending" :error="mk.rotation.ok ? '' : mk.rotation.err"
              :empty="mk.rotation.ok"
              empty-text="行业排名变化数据不可用"
            />
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>连板梯队</h3>
            <span class="meta">晋级率 = 历史同连板数次日再涨停概率</span>
          </div>
          <div class="panel-body">
            <LadderPanel
              v-if="mk.ladder.ok && mk.ladder.data.tiers?.length"
              :data="mk.ladder.data"
            />
            <StateLine
              v-else
              :loading="!mk.ladder.ok && mk.ladder.pending" :error="mk.ladder.ok ? (mk.ladder.data.error ?? '') : mk.ladder.err"
              :empty="mk.ladder.ok && !mk.ladder.data.error"
              empty-icon="🪜"
              :empty-text="`${mk.ladder.ok ? mk.ladder.data.as_of || '' : ''} 无连板梯队数据`"
            />
          </div>
        </div>

        <LhbPanel v-if="mk.lhb.ok" :data="mk.lhb.data" />
        <div v-else class="panel">
          <div class="panel-head"><h3>龙虎榜 · 净买入</h3></div>
          <div class="panel-body"><StateLine :loading="!mk.lhb.ok && mk.lhb.pending" :error="mk.lhb.err" /></div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>涨跌分布</h3>
            <span class="meta">
              全市场 · 按日涨跌幅分桶{{ distTotal > 0 ? ` · 合计 ${int(distTotal)} 只` : '' }}
            </span>
          </div>
          <div class="panel-body">
            <DistributionChart v-if="distTotal > 0" :buckets="distribution" />
            <StateLine
              v-else
              :loading="!mk.lists.ok && mk.lists.pending" :error="mk.lists.ok ? '' : mk.lists.err"
              :empty="mk.lists.ok"
              :empty-text="
                distribution.length
                  ? `${lists?.as_of || ''} 各档计数均为 0(接口返回如此, 非渲染问题)`
                  : '暂无涨跌分布数据'
              "
            />
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3>行业 / 概念涨幅榜</h3>
            <span class="meta">今日 · 点行看成分股</span>
          </div>
          <div class="panel-body">
            <div class="grid-2">
              <div>
                <div class="flow-col-title" style="color: var(--text-2)">🏭 行业</div>
                <div v-if="mk.industry.ok" class="rank-list">
                  <div
                    v-for="(s, i) in mk.industry.data.top.slice(0, 8)"
                    :key="s.sector"
                    class="rank-row clickable"
                    role="button"
                    tabindex="0"
                    @click="openSectorDetail('industry', s.sector)"
                    @keydown.enter.prevent="openSectorDetail('industry', s.sector)"
                    @keydown.space.prevent="openSectorDetail('industry', s.sector)"
                  >
                    <span class="rank-idx">{{ i + 1 }}</span>
                    <span class="rank-name">{{ s.sector }}<span class="rank-sub"> {{ s.count }}只</span></span>
                    <span class="rank-val num" :class="tone(s.chg)">{{ pct(s.chg) }}</span>
                  </div>
                </div>
                <StateLine v-else :loading="!mk.industry.ok && mk.industry.pending" :error="mk.industry.err" />
              </div>
              <div>
                <div class="flow-col-title" style="color: var(--text-2)">💡 概念</div>
                <div v-if="mk.concept.ok" class="rank-list">
                  <div
                    v-for="(s, i) in mk.concept.data.top.slice(0, 8)"
                    :key="s.sector"
                    class="rank-row clickable"
                    role="button"
                    tabindex="0"
                    @click="openSectorDetail('concept', s.sector)"
                    @keydown.enter.prevent="openSectorDetail('concept', s.sector)"
                    @keydown.space.prevent="openSectorDetail('concept', s.sector)"
                  >
                    <span class="rank-idx">{{ i + 1 }}</span>
                    <span class="rank-name">{{ s.sector }}<span class="rank-sub"> {{ s.count }}只</span></span>
                    <span class="rank-val num" :class="tone(s.chg)">{{ pct(s.chg) }}</span>
                  </div>
                </div>
                <StateLine v-else :loading="!mk.concept.ok && mk.concept.pending" :error="mk.concept.err" />
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="section-label">
        <h2>排行榜</h2>
        <span class="n">market_lists · divergence · hot_stocks</span>
      </div>
      <!-- 四榜与旧 PC / 移动端同一组(market_lists 的 top_gainers/top_losers/turnover_leaders/
           active_leaders)。4 块在 ≤1300px 折成 2+2, 正好填满。 -->
      <div class="grid-4">
        <div v-for="lp in LIST_PANELS" :key="lp.key" class="panel">
          <div class="panel-head">
            <h3 :class="lp.cls" :style="lp.cls ? undefined : 'color: var(--text-2)'">{{ lp.title }}</h3>
            <span class="meta">{{ lp.meta }}</span>
          </div>
          <div class="panel-body">
            <div v-if="lists" class="rank-list">
              <div v-for="(r, i) in lists[lp.key].slice(0, 8)" :key="r.symbol" class="rank-row">
                <span class="rank-idx">{{ i + 1 }}</span>
                <span class="rank-name">{{ r.name }}<span class="rank-sub"> {{ r.symbol }}</span></span>
                <span class="rank-val num" :class="listTone(lp.key, r)">{{ listVal(lp.key, r) }}</span>
              </div>
              <StateLine v-if="!lists[lp.key].length" :empty="true" empty-text="暂无数据" />
            </div>
            <StateLine v-else :loading="!mk.lists.ok && mk.lists.pending" :error="mk.lists.ok ? '' : mk.lists.err" />
          </div>
        </div>
      </div>

      <!-- 热度榜 + 资金背离(divergence_ranking: 大成交额里超额收益为正的吸筹 / 为负的出货)。
           三块用 .keep-3: 普通 .grid-3 在 ≤1300px 折成两栏会剩一块独占一行、右边空着。
           背离查询失败时后端回 {up:[], down:[]}、不带 days —— 那时不显示"近N日",
           两个列表各自走空态, 不去猜是查询失败还是真的没有。 -->
      <div class="grid-3 keep-3">
        <div class="panel">
          <div class="panel-head">
            <h3 style="color: var(--accent)">🔥 热度榜</h3>
            <span class="meta">近{{ mk.hot.ok ? mk.hot.data.days : 3 }}天</span>
          </div>
          <div class="panel-body">
            <div v-if="mk.hot.ok" class="rank-list">
              <div v-for="(r, i) in mk.hot.data.items.slice(0, 8)" :key="r.code" class="rank-row">
                <span class="rank-idx">{{ i + 1 }}</span>
                <span class="rank-name">{{ r.name }}<span class="rank-sub"> {{ r.code }}</span></span>
                <span class="rank-val num">{{ int(r.count) }}</span>
              </div>
            </div>
            <StateLine v-else :loading="!mk.hot.ok && mk.hot.pending" :error="mk.hot.err" />
          </div>
        </div>
        <div class="panel">
          <div class="panel-head">
            <h3 class="bull">💰 资金吸筹</h3>
            <span v-if="mk.divergence.ok && mk.divergence.data.days != null" class="meta">
              近{{ mk.divergence.data.days }}日
            </span>
          </div>
          <div class="panel-body">
            <template v-if="mk.divergence.ok">
              <div v-if="mk.divergence.data.up?.length" class="rank-list">
                <div v-for="(r, i) in mk.divergence.data.up.slice(0, 8)" :key="r.code" class="rank-row">
                  <span class="rank-idx">{{ i + 1 }}</span>
                  <span class="rank-name">
                    {{ r.name || r.code }}<span class="rank-sub"> {{ r.name ? r.code + ' · ' : '' }}{{ yi(r.avg_amount) }}</span>
                  </span>
                  <span class="rank-val num" :class="tone(r.excess)">{{ pct(r.excess) }}</span>
                </div>
              </div>
              <StateLine v-else :empty="true" empty-text="暂无吸筹标的" />
            </template>
            <StateLine v-else :loading="!mk.divergence.ok && mk.divergence.pending" :error="mk.divergence.err" />
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3 class="bear">🩸 资金出货</h3>
            <span v-if="mk.divergence.ok && mk.divergence.data.days != null" class="meta">
              近{{ mk.divergence.data.days }}日
            </span>
          </div>
          <div class="panel-body">
            <template v-if="mk.divergence.ok">
              <div v-if="mk.divergence.data.down?.length" class="rank-list">
                <div v-for="(r, i) in mk.divergence.data.down.slice(0, 8)" :key="r.code" class="rank-row">
                  <span class="rank-idx">{{ i + 1 }}</span>
                  <span class="rank-name">
                    {{ r.name || r.code }}<span class="rank-sub"> {{ r.name ? r.code + ' · ' : '' }}{{ yi(r.avg_amount) }}</span>
                  </span>
                  <span class="rank-val num" :class="tone(r.excess)">{{ pct(r.excess) }}</span>
                </div>
              </div>
              <StateLine v-else :empty="true" empty-text="暂无出货标的" />
            </template>
            <StateLine v-else :loading="!mk.divergence.ok && mk.divergence.pending" :error="mk.divergence.err" />
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h3>盘中信号</h3>
          <span class="meta">原「买入计划」数据源并入</span>
        </div>
        <div class="panel-body">
          <div class="faint" style="font-size: 11px; margin-bottom: 8px">
            平台级候选池: 利好快讯 × 因子筛出, 供关注; 与你跟随的模型无关。
          </div>
          <template v-if="recs?.items?.length">
            <div v-for="(r, i) in recs.items.slice(0, 12)" :key="r.code || i" class="deal-row">
              <span>
                {{ r.name || r.code }}
                <span class="pos-code num">{{ r.code }}</span>
                <span v-if="r.event_type" class="src-tag">{{ r.event_type }}</span>
                <span v-if="r.reason" class="reason" style="margin-left: 8px">{{ r.reason }}</span>
              </span>
              <span class="num" style="display: flex; align-items: center; gap: 8px">
                {{ r.strength || '—' }}
                <span class="faint">{{ int(r.buy_score) }}</span>
                <button type="button" class="diag-btn" @click="openDiagnose(r.code, r.name)">诊断</button>
              </span>
            </div>
          </template>
          <!-- 快照没取到时不能说"今日暂无信号" —— 后端没这么说, 是压根没连上 -->
          <StateLine v-else-if="snapError || recsError" :error="snapError || recsError" />
          <StateLine v-else :empty="true" empty-icon="📡" :empty-text="signalEmpty" />
        </div>
      </div>
    </template>

    <SectorDetailModal :state="sectorDrill" @close="sectorDrill.open = false" />
  </div>
</template>
