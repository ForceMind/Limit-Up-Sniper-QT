<script setup lang="ts">

import { computed, ref } from 'vue'
import ListPager from './ListPager.vue'
import Modal from './Modal.vue'
import StateLine from './StateLine.vue'
import { useDateLookback } from '@/composables/useDate'
import { usePager } from '@/composables/usePager'
import { DASH, int, money, num, pct, signedMoney, tone } from '@/utils/format'
import { dealTime, RANGE_OPTIONS, rangeCut, sideText, sideTone, type RangeKey } from '@/utils/trade'
import type { ClosedPosition } from '@/api/types'

const props = defineProps<{ rows: ClosedPosition[] }>()

const { maxDate } = useDateLookback()

const range = ref<RangeKey>('1m')
const filtered = computed(() => {
  const cut = rangeCut(range.value, maxDate)
  return cut ? props.rows.filter((c) => String(c.exit_date || '') >= cut) : props.rows
})
const pager = usePager(filtered)

function setRange(k: RangeKey): void {
  range.value = k
  pager.reset()
}

/** 收益率 = 净盈亏 / 买入总额(成本口径); 买入额为 0 或缺失时不显示, 不除零 */
function closedPct(c: ClosedPosition): string {
  const cost = c.total_buy_amount
  const p = c.net_pnl
  if (!Number.isFinite(cost) || cost <= 0 || !Number.isFinite(p)) return ''
  return pct((p / cost) * 100)
}

function rowKey(c: ClosedPosition): string {
  return `${c.code}-${c.entry_date}-${c.exit_date}-${c.exit_time}`
}

// 每日成交明细已随 closed_positions 一起下发(position_lifecycle._summarize_cycle 的
// trades 字段), 纯本地展开, 不发新请求。
const detail = ref<ClosedPosition | null>(null)
</script>

<template>
  <div class="panel">
    <div class="panel-head list-filter-head">
      <span class="faint" style="font-size: 11px">清仓时间</span>
      <button
        v-for="o in RANGE_OPTIONS"
        :key="'crange-' + o.key"
        type="button"
        class="head-btn"
        :class="{ accent: range === o.key }"
        @click="setRange(o.key)"
      >
        {{ o.label }}
      </button>
      <span class="meta">共 {{ filtered.length }} 笔</span>
    </div>
    <div class="panel-body tight table-scroll">
      <table v-if="pager.shown.value.length" class="data-table">
        <thead>
          <tr>
            <th class="txt">证券</th>
            <th class="txt">建仓时间</th>
            <th class="txt">清仓时间</th>
            <th title="建仓日到清仓日之间的交易日数">持有交易日</th>
            <th title="这一段持仓周期里的买入 / 卖出成交笔数">买/卖笔数</th>
            <th>买入总额</th>
            <th>卖出总额</th>
            <th>费用</th>
            <th>净盈亏</th>
            <th class="txt" style="min-width: 240px">决策依据(建仓/清仓)</th>
            <th>明细</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="c in pager.shown.value"
            :key="rowKey(c)"
            tabindex="0"
            @click="detail = c"
            @keydown.enter.prevent="detail = c"
            @keydown.space.prevent="detail = c"
          >
            <td class="txt">{{ c.name || c.code }} <span class="pos-code">{{ c.code }}</span></td>
            <td class="txt">{{ dealTime({ date: c.entry_date, time: c.entry_time }) }}</td>
            <td class="txt">{{ dealTime({ date: c.exit_date, time: c.exit_time }) }}</td>
            <!-- 后端对历史脏日期如实给 null, 不编天数 -->
            <td class="num">{{ c.holding_days != null ? int(c.holding_days) : DASH }}</td>
            <td class="num">{{ int(c.buy_count) }} / {{ int(c.sell_count) }}</td>
            <td class="num">{{ money(c.total_buy_amount) }}</td>
            <td class="num">{{ money(c.total_sell_amount) }}</td>
            <td class="num">{{ money(c.total_fee) }}</td>
            <td class="num" :class="tone(c.net_pnl)">
              {{ signedMoney(c.net_pnl) }}
              <span v-if="closedPct(c)" class="faint">({{ closedPct(c) }})</span>
            </td>
            <td class="txt" style="font-size: 11.5px">
              <div class="faint">建 {{ c.entry_reason || DASH }}</div>
              <div class="faint">清 {{ c.exit_reason || DASH }}</div>
            </td>
            <td class="num accent">明细 ›</td>
          </tr>
        </tbody>
      </table>
      <StateLine v-else :empty="true" empty-icon="📄" empty-text="该时间段内暂无已清仓记录" />
    </div>
    <ListPager :page="pager.page.value" :pages="pager.pages.value" @prev="pager.prev" @next="pager.next" />

    <!-- Modal 自己 Teleport 到 body, 放在根元素里只是让本组件保持单根(KeepAlive 缓存用) -->
    <Modal
      :open="!!detail"
      title="逐笔明细"
      :meta="
        detail
          ? `${detail.name || detail.code} · ${detail.code}` +
            (detail.holding_days != null ? ` · 持有 ${detail.holding_days} 个交易日` : '')
          : ''
      "
      @close="detail = null"
    >
      <template v-if="detail">
        <StateLine v-if="!detail.trades?.length" :empty="true" empty-text="暂无逐笔明细" />
        <div v-else>
          <div v-for="(t, i) in detail.trades" :key="'cdt-' + i" class="deal-row">
            <span>
              <b :class="sideTone(t.side)">{{ sideText(t.side) }}</b>
              <span class="faint" style="margin-left: 8px">{{ t.date }} {{ t.time }}</span>
            </span>
            <span class="num">{{ num(t.price, 3) }} × {{ int(t.qty) }} = {{ money(t.amount) }}</span>
          </div>
        </div>
      </template>
    </Modal>
  </div>
</template>
