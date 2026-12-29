<script setup lang="ts">
/**
 * 持仓/交割 · 每日复盘子页签(功能对等补齐第6批): 按**买入日**归集盈亏的月历 + 选中某天
 * 看那天买入的逐笔结局。交互照旧 PC(index.html 的 calendarWeeks/calShift/calSelectDay),
 * 口径表述按后端真实实现改正, 不沿用旧 PC 的"每日盈亏""N单":
 *
 *   - 数据是 trading_account.plan_history(common.py::_build_plan_history): 每格金额 =
 *     那天买入的几笔到现在的累计结果(已卖出记已实现, 未卖出按现价浮动), 不是账户当天
 *     的盈亏。某月卖出、更早买入的那笔记在买入那天, 所以"只有卖出的月份"会是空月。
 *   - 源数据只取最近 trades_cap 笔成交(与成交页签同一个窗口), trades_truncated 时说出来。
 *   - 持有中且拿不到现价的买单 outcome.pnl 是 null, 后端加总当 0 —— 格子加角标、
 *     明细写"N 笔缺现价, 未计入", 明细行显示「—」, 不显示 0。
 */
import { computed, ref } from 'vue'
import StateLine from './StateLine.vue'
import { useDateLookback } from '@/composables/useDate'
import { DASH, num, pct, signedMoney, tone } from '@/utils/format'
import type { PlanHistoryDay } from '@/api/types'

const props = defineProps<{
  days: PlanHistoryDay[]
  truncated: boolean
  cap?: number
}>()

const { asOf, maxDate } = useDateLookback()

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']

/** 本地日历日 → YYYY-MM-DD。只读年月日三个本地分量, 不经过 toISOString(那是 UTC 日期,
 *  上海 0~8 点会差一天, 同 useDate.ts / trade.ts 里已经踩过的坑)。 */
function ymd(d: Date): string {
  const p = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const MONTH_RE = /^\d{4}-\d{2}$/
const maxMonth = maxDate.slice(0, 7)

/** 默认看所选日期(没选=今天)所在月。换日期时整页随 RouterView 重建, 这里只需挂载时读一次。 */
function initialMonth(): string {
  const m = (asOf.value || maxDate).slice(0, 7)
  return MONTH_RE.test(m) ? m : maxMonth
}
const month = ref(initialMonth())
const selected = ref('')

const canNext = computed(() => month.value < maxMonth)

function shiftMonth(delta: number): void {
  const [y, m] = month.value.split('-').map(Number)
  const next = ymd(new Date(y, m - 1 + delta, 1)).slice(0, 7)
  if (next > maxMonth) return
  month.value = next
  selected.value = ''
}

const byDate = computed<Record<string, PlanHistoryDay>>(() => {
  const out: Record<string, PlanHistoryDay> = {}
  for (const d of props.days) out[d.date] = d
  return out
})

/** 当天拿不到现价(outcome.pnl 为 null)的买单数 —— 后端加总时把它们当 0 计了 */
function missingCount(d: PlanHistoryDay): number {
  return d.signals.filter((s) => s.outcome?.pnl == null).length
}

interface Cell {
  date: string
  day: number
  inMonth: boolean
  /** 只有本月格才挂数据; 相邻月的格子只占位(弱化), 不显示也不可点 */
  data: PlanHistoryDay | null
  missing: number
}

/** 6 行 × 7 列, 周一在前。每格各自用 new Date(y, m-1, d) 构造, 溢出的日数由 Date 自己进位到相邻月。 */
const cells = computed<Cell[]>(() => {
  const [y, m] = month.value.split('-').map(Number)
  const lead = (new Date(y, m - 1, 1).getDay() + 6) % 7 // getDay() 周日=0 → 周一=0
  const out: Cell[] = []
  for (let i = 0; i < 42; i++) {
    const d = new Date(y, m - 1, 1 - lead + i)
    const inMonth = d.getMonth() === m - 1
    const date = ymd(d)
    const data = inMonth ? (byDate.value[date] ?? null) : null
    out.push({ date, day: d.getDate(), inMonth, data, missing: data ? missingCount(data) : 0 })
  }
  return out
})

const monthDayCount = computed(() => cells.value.filter((c) => c.data).length)

/** 窗口内最早一个买入日 —— 空月早于它且窗口被截断时, 空月很可能是截断造成的 */
const earliest = computed(() =>
  props.days.reduce((min, d) => (!min || d.date < min ? d.date : min), ''),
)
const emptyMonthText = computed(() => {
  const base = `${month.value} 没有买入记录`
  if (props.truncated && earliest.value && month.value < earliest.value.slice(0, 7)) {
    return `${base}; 该月早于窗口内最早一个买入日(${earliest.value}), 可能是只统计最近 ${props.cap ?? 400} 笔成交造成的缺失`
  }
  return base
})

function toggle(c: Cell): void {
  if (!c.data) return
  selected.value = selected.value === c.date ? '' : c.date
}

function cellLabel(c: Cell): string {
  if (!c.data) return c.date
  const miss = c.missing ? ` · ${c.missing} 笔缺现价未计入` : ''
  return `${c.date} · ${c.data.signal_count} 笔买入 · 合计 ${signedMoney(c.data.total_pnl)}${miss}`
}

const selectedDay = computed(() => (selected.value ? (byDate.value[selected.value] ?? null) : null))
const selectedMissing = computed(() => (selectedDay.value ? missingCount(selectedDay.value) : 0))
</script>

<template>
  <div class="panel">
    <div class="panel-head list-filter-head">
      <h3>按买入日归集的盈亏</h3>
      <template v-if="days.length">
        <button type="button" class="head-btn" @click="shiftMonth(-1)">‹ 上月</button>
        <span class="cal-month num">{{ month }}</span>
        <button
          type="button"
          class="head-btn"
          :disabled="!canNext"
          :title="canNext ? '' : '已是当前月'"
          @click="shiftMonth(1)"
        >
          下月 ›
        </button>
        <span class="meta">本月 {{ monthDayCount }} 个买入日</span>
      </template>
    </div>
    <div class="panel-body">
      <p class="cal-note">
        每格是当天买入的那几笔到现在的结果(已卖出计已实现, 未卖出按现价浮动), 不是账户当天的盈亏。
      </p>
      <div v-if="truncated" class="cal-warn">
        只统计最近 {{ cap ?? 400 }} 笔成交, 更早的月份可能缺失或不完整。
      </div>

      <template v-if="days.length">
        <!-- 空月提示放在网格上方: 放下方时 1280×800 下要滚过一整屏空格子才看得到 -->
        <StateLine v-if="!monthDayCount" :empty="true" :empty-text="emptyMonthText" />
        <div class="cal-grid">
          <div v-for="w in WEEKDAYS" :key="'wd-' + w" class="cal-wd">周{{ w }}</div>
          <div
            v-for="c in cells"
            :key="c.date"
            class="cal-cell"
            :class="{ out: !c.inMonth, has: !!c.data, selected: selected === c.date }"
            :data-date="c.date"
            :role="c.data ? 'button' : undefined"
            :tabindex="c.data ? 0 : undefined"
            :aria-pressed="c.data ? selected === c.date : undefined"
            :aria-label="c.data ? cellLabel(c) : undefined"
            @click="toggle(c)"
            @keydown.enter.prevent="toggle(c)"
            @keydown.space.prevent="toggle(c)"
          >
            <div class="cal-top">
              <span class="cal-day">{{ c.day }}</span>
              <span v-if="c.data" class="cal-count">{{ c.data.signal_count }} 笔买入</span>
            </div>
            <div v-if="c.data" class="cal-amt num" :class="tone(c.data.total_pnl)">
              {{ signedMoney(c.data.total_pnl) }}<span
                v-if="c.missing"
                class="cal-flag"
                :title="`${c.missing} 笔缺现价, 未计入合计`"
              >缺价</span>
            </div>
          </div>
        </div>
      </template>
      <StateLine v-else :empty="true" empty-icon="🗓" empty-text="暂无每日复盘(有成交后按日展示)" />
    </div>

    <template v-if="selectedDay">
      <div class="panel-head cal-detail-head">
        <h3 class="num">{{ selectedDay.date }}</h3>
        <span class="faint">{{ selectedDay.signal_count }} 笔买入</span>
        <span>
          已实现 <b class="num" :class="tone(selectedDay.realized_pnl)">{{ signedMoney(selectedDay.realized_pnl) }}</b>
          · 浮动 <b class="num" :class="tone(selectedDay.float_pnl)">{{ signedMoney(selectedDay.float_pnl) }}</b>
        </span>
        <span v-if="selectedMissing" class="src-tag">{{ selectedMissing }} 笔缺现价, 未计入</span>
        <span class="meta">再点一次该日取消选中</span>
      </div>
      <div class="panel-body tight table-scroll">
        <table class="data-table static-rows">
          <thead>
            <tr>
              <th class="txt">证券</th>
              <th class="txt">买入</th>
              <th class="txt">卖出</th>
              <th>收益%</th>
              <th>收益¥</th>
              <th class="txt">状态</th>
              <th class="txt" style="min-width: 240px">逻辑</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(s, i) in selectedDay.signals" :key="`${s.code}-${s.execute_on}-${i}`">
              <td class="txt">
                <span class="pos-name">{{ s.name || s.code }}</span>
                <span class="pos-code num">{{ s.code }}</span>
              </td>
              <td class="txt num">
                {{ s.execute_on || DASH }}
                <span class="faint">@ {{ num(s.outcome.buy_price, 3) }}</span>
              </td>
              <!-- 已卖出 = 卖出日 + 卖出价; 持有中 = "持有中 · 现价 x", 拿不到现价时 x 是「—」
                   (旧 PC 这里会拼出"- 现价"这种半截话)。中文与数字分开放: 中文不走 .num 等宽字体 -->
              <td v-if="s.outcome.status === '已卖出'" class="txt">
                <span class="num">{{ s.outcome.sell_date || DASH }}</span>
                <span class="faint num"> @ {{ num(s.outcome.sell_price, 3) }}</span>
              </td>
              <td v-else class="txt">
                <span class="faint">持有中 · 现价 </span>
                <span class="num">{{ num(s.outcome.last_price, 3) }}</span>
              </td>
              <td class="num" :class="tone(s.outcome.pnl_pct)">{{ pct(s.outcome.pnl_pct) }}</td>
              <td class="num" :class="tone(s.outcome.pnl)">{{ signedMoney(s.outcome.pnl) }}</td>
              <!-- 持有中 = 红色浅底(仓位还在), 已卖出 = 中性灰(已了结)。旧 PC 的 statusClass 按
                   "持仓中"判色, 与后端实际写的"持有中"对不上, 持有中一直落到默认灰 —— 这里按后端真值判 -->
              <td class="txt">
                <span class="chip" :class="s.outcome.status === '持有中' ? 'up' : 'plain'">
                  {{ s.outcome.status || DASH }}
                </span>
              </td>
              <td class="txt" style="font-size: 11.5px">
                <div class="faint">{{ s.reason || DASH }}</div>
                <div v-if="s.outcome.sell_reason" class="faint">卖出: {{ s.outcome.sell_reason }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>
