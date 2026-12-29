<script setup lang="ts">

import { computed, ref } from 'vue'
import ListPager from './ListPager.vue'
import MinuteChart from './MinuteChart.vue'
import StateLine from './StateLine.vue'
import { apiGet, errText } from '@/api/client'
import { useDateLookback } from '@/composables/useDate'
import { usePager } from '@/composables/usePager'
import { DASH, int, money, num, tone } from '@/utils/format'
import { dealTime, RANGE_OPTIONS, rangeCut, sideTone, type RangeKey } from '@/utils/trade'
import type { DealRow, MinuteMark, MinuteRow, StockMinuteResp } from '@/api/types'

const props = defineProps<{
  todayDeals: DealRow[]
  historyDeals: DealRow[]
  truncated: boolean
  cap?: number
}>()

const { maxDate } = useDateLookback()

type DealSide = 'all' | 'BUY' | 'SELL'
const sideOptions: Array<{ key: DealSide; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'BUY', label: '买入' },
  { key: 'SELL', label: '卖出' },
]

const dealTab = ref<'today' | 'history'>('today')
const dealSide = ref<DealSide>('all')
const dealRange = ref<RangeKey>('7d')

/** "买入"只含真实买入 —— 同步持仓(开始跟随时接管模型现有持仓)不算买入 */
function bySide(rows: DealRow[]): DealRow[] {
  if (dealSide.value === 'all') return rows
  return rows.filter(
    (r) => String(r.side || '').toUpperCase() === dealSide.value && !(dealSide.value === 'BUY' && r.seed_sync),
  )
}

/** 时间筛选在前端做: 后端一次性给最近 trades_cap 笔, 不为每次筛选多打一趟接口 */
const historyFiltered = computed(() => {
  const cut = rangeCut(dealRange.value, maxDate)
  const rows = bySide(props.historyDeals)
  return cut ? rows.filter((r) => String(r.date || '') >= cut) : rows
})
const pager = usePager(historyFiltered)
const todayFiltered = computed(() => bySide(props.todayDeals))

const shown = computed(() => (dealTab.value === 'today' ? todayFiltered.value : pager.shown.value))
/** 只分当前页, 与 shown 同源 */
const shownByDate = computed(() => {
  const groups: Record<string, DealRow[]> = {}
  for (const r of shown.value) {
    const d = String(r.date || '未知')
    groups[d] = groups[d] || []
    groups[d].push(r)
  }
  return Object.keys(groups)
    .sort()
    .reverse()
    .map((d) => ({ date: d, records: groups[d] }))
})

function setSide(k: DealSide): void {
  dealSide.value = k
  pager.reset()
}
function setRange(k: RangeKey): void {
  dealRange.value = k
  pager.reset()
}

// —— 点一笔成交展开当日分时 + 买卖点(复用 MinuteChart) ————————————————
interface DealChartState {
  loading: boolean
  rows: MinuteRow[]
  error: string
  /** 后端实际返回的日期(请求日没有分钟K时会回退) */
  date: string
}
const charts = ref<Record<string, DealChartState>>({})
const chartOpen = ref('')

function chartId(deal: DealRow): string {
  return String(deal.deal_id || `${deal.code}-${deal.date}-${deal.side}`)
}

async function toggleChart(deal: DealRow): Promise<void> {
  const id = chartId(deal)
  if (chartOpen.value === id) {
    chartOpen.value = ''
    return
  }
  chartOpen.value = id
  if (charts.value[id]) return // 已缓存(含正在加载中的那份)
  charts.value[id] = { loading: true, rows: [], error: '', date: '' }
  try {
    const res = await apiGet<StockMinuteResp>('/api/quant/stock_minute', {
      code: deal.code,
      date: deal.date || undefined,
    })
    charts.value[id] = { loading: false, rows: res.rows ?? [], error: '', date: res.date || '' }
  } catch (e) {
    // 失败就说失败, 不回退成空数组冒充"这天没有分时"
    charts.value[id] = { loading: false, rows: [], error: errText(e), date: '' }
  }
}

/** 买卖点只标**这笔成交自己那天**的分时图; 后端回退到别的日期时不标, 标上去就是错的位置 */
function chartMarks(deal: DealRow): MinuteMark[] {
  const st = charts.value[chartId(deal)]
  if (!st?.date || !deal.time || deal.date !== st.date) return []
  return [{ t: String(deal.time).slice(0, 5), side: deal.side, price: deal.price }]
}

const COLS = 13
</script>

<template>
  <div class="panel">
    <div class="panel-head list-filter-head">
      <button type="button" class="head-btn" :class="{ accent: dealTab === 'today' }" @click="dealTab = 'today'">
        今日 {{ todayDeals.length }}
      </button>
      <button type="button" class="head-btn" :class="{ accent: dealTab === 'history' }" @click="dealTab = 'history'">
        历史 {{ historyDeals.length }}
      </button>
      <!-- 方向与时间两组都有「全部」, 各带一个组名, 不然两个「全部」分不清管的是哪一组 -->
      <span class="faint" style="font-size: 11px">方向</span>
      <button
        v-for="o in sideOptions"
        :key="'side-' + o.key"
        type="button"
        class="head-btn"
        :class="{ accent: dealSide === o.key }"
        @click="setSide(o.key)"
      >
        {{ o.label }}
      </button>
      <template v-if="dealTab === 'history'">
        <span class="faint" style="font-size: 11px">时间</span>
        <button
          v-for="o in RANGE_OPTIONS"
          :key="'range-' + o.key"
          type="button"
          class="head-btn"
          :class="{ accent: dealRange === o.key }"
          @click="setRange(o.key)"
        >
          {{ o.label }}
        </button>
      </template>
      <span class="meta">
        {{ dealTab === 'today' ? todayFiltered.length : historyFiltered.length }} 笔
        <span v-if="truncated" class="src-tag" :title="`后端只下发最近 ${cap ?? 400} 笔成交, 更早的不在这张表里`">
          仅最近 {{ cap ?? 400 }} 笔
        </span>
      </span>
    </div>
    <div class="panel-body tight table-scroll">
      <table v-if="shown.length" class="data-table">
        <thead>
          <tr>
            <th class="txt">成交时间</th>
            <th class="txt">方向</th>
            <th class="txt">证券</th>
            <th>数量</th>
            <th>价格</th>
            <th>成交金额</th>
            <th>佣金</th>
            <th>印花税</th>
            <th>过户费</th>
            <th title="按模拟盘配置估算的买卖价差与滑点">冲击成本*</th>
            <th>清算金额</th>
            <th>已实现</th>
            <th class="txt" style="min-width: 220px">原因</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="grp in shownByDate" :key="'dg-' + grp.date">
            <tr class="group-row">
              <td :colspan="COLS" class="txt">{{ grp.date }} · {{ grp.records.length }} 笔</td>
            </tr>
            <template v-for="deal in grp.records" :key="chartId(deal)">
              <!-- 行可点(展开当日分时), 键盘也要能进入并展开 -->
              <tr
                tabindex="0"
                :aria-expanded="chartOpen === chartId(deal)"
                @click="toggleChart(deal)"
                @keydown.enter.prevent="toggleChart(deal)"
                @keydown.space.prevent="toggleChart(deal)"
              >
                <td class="txt">{{ dealTime(deal) }}</td>
                <td class="txt" :class="deal.seed_sync ? 'faint' : sideTone(deal.side)">
                  {{ deal.direction || deal.side }}
                </td>
                <td class="txt">{{ deal.name }} <span class="pos-code">{{ deal.code }}</span></td>
                <td class="num">{{ int(deal.qty) }}</td>
                <td class="num">{{ num(deal.price, 3) }}</td>
                <td class="num">{{ money(deal.amount) }}</td>
                <td class="num">{{ money(deal.commission) }}</td>
                <td class="num">{{ money(deal.stamp_duty) }}</td>
                <td class="num">{{ money(deal.transfer_fee) }}</td>
                <td class="num faint">{{ money(deal.impact_cost) }}</td>
                <td class="num" :class="tone(deal.net_amount)">{{ money(deal.net_amount) }}</td>
                <!-- 买入没有已实现盈亏, 显示「—」而非 0.00(与移动端同口径) -->
                <td class="num" :class="deal.side === 'BUY' ? 'faint' : tone(deal.realized_pnl)">
                  {{ deal.side === 'BUY' ? DASH : money(deal.realized_pnl) }}
                </td>
                <td class="txt faint" style="font-size: 11.5px">{{ deal.reason || DASH }}</td>
              </tr>
              <tr v-if="chartOpen === chartId(deal)" class="chart-row">
                <td :colspan="COLS" class="deal-chart-cell">
                  <div v-if="charts[chartId(deal)]?.loading" class="state-line">分时加载中…</div>
                  <div v-else-if="charts[chartId(deal)]?.error" class="state-line error">
                    分时取数失败: {{ charts[chartId(deal)]?.error }}
                  </div>
                  <template v-else-if="charts[chartId(deal)]?.rows.length">
                    <div
                      v-if="charts[chartId(deal)]!.date && charts[chartId(deal)]!.date !== deal.date"
                      class="faint"
                      style="font-size: 11px; margin-bottom: 4px"
                    >
                      {{ deal.date }} 无分钟K, 显示的是 {{ charts[chartId(deal)]!.date }} 的分时(不标买卖点)
                    </div>
                    <MinuteChart :rows="charts[chartId(deal)]!.rows" :marks="chartMarks(deal)" :height="120" />
                  </template>
                  <div v-else class="faint" style="font-size: 11px">该日无分时数据</div>
                </td>
              </tr>
            </template>
          </template>
        </tbody>
      </table>
      <StateLine
        v-else
        :empty="true"
        empty-icon="🧾"
        :empty-text="dealTab === 'today' ? '今日暂无成交' : '该时间段内无历史成交'"
      />
      <p class="chart-foot" style="padding: 10px 15px 4px">
        * 冲击成本为买卖价差与滑点的估算值，按模拟盘配置计入。
      </p>
    </div>
    <ListPager
      v-if="dealTab === 'history'"
      :page="pager.page.value"
      :pages="pager.pages.value"
      @prev="pager.prev"
      @next="pager.next"
    />
  </div>
</template>
