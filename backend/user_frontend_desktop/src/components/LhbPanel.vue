<script setup lang="ts">

import { computed, ref } from 'vue'
import type { LhbResp, LhbSeat } from '@/api/types'
import { LOGIN_REQUIRED_TEXT, useLhbDrill } from '@/composables/useLhbDrill'
import { compactMoney, tone } from '@/utils/format'
import LhbReviewModal from './LhbReviewModal.vue'
import SeatProfilesModal from './SeatProfilesModal.vue'
import StateLine from './StateLine.vue'

const props = defineProps<{ data: LhbResp }>()

const { seats, review, profiles, toggleSeats, openReview, openProfiles } = useLhbDrill()

/**
 * 默认只列前 10 条(仪表盘同屏), 可以展开看全部。旧 PC 列 40 条、移动端不截断, 只列 10 条
 * 又不给入口, 后面的几十条就被藏掉了。金额用 compactMoney(不足 1 亿显示"万"), 比旧 PC 恒写
 * "0.0X亿"好读, 属有意改动。
 */
const PREVIEW_N = 10
const showAll = ref(false)
const rows = computed(() => (showAll.value ? props.data.items : props.data.items.slice(0, PREVIEW_N)))

/** 条长基准取**当前显示的行**的最大净买入 —— 收起时用全部条目会让前十条全挤成短条。 */
const maxNet = computed(() =>
  Math.max(1, ...rows.value.map((i) => Math.abs(i.net_amount || 0))),
)

function rowKey(code: string, date: string): string {
  return `${String(date || '').slice(0, 10)}_${String(code || '').slice(0, 6)}`
}

/** 席位明细里的一行金额: 买方看买入额, 卖方看卖出额(净额另外单列)。 */
function sideAmount(s: LhbSeat, side: 'buy' | 'sell'): string {
  return compactMoney(side === 'buy' ? s.buy : s.sell)
}

/**
 * 席位名的悬停全名。列宽有限, 长营业部名会被 ellipsis 截掉; 更要紧的是识别出游资时
 * 界面只显示游资代号(与移动端一致), 底下那个营业部名就完全看不到了 —— 收进 title,
 * 不让"显示得更好看"变成"信息丢了"。
 */
function seatTitle(s: LhbSeat): string {
  return s.tag ? `${s.tag} · ${s.dept}` : s.dept
}
</script>

<template>
  <div class="panel">
    <div class="panel-head">
      <h3>龙虎榜 · 净买入</h3>
      <button type="button" class="head-btn accent" @click="openReview">🐉 AI 复盘</button>
      <button type="button" class="head-btn" @click="openProfiles">🎯 游资画像</button>
      <span class="meta">{{ data.latest_date || '—' }} · 点行展开席位</span>
    </div>

    <div class="panel-body tight">
      <table v-if="rows.length" class="lhb-table">
        <tbody>
          <template v-for="r in rows" :key="r.symbol + r.date">
            <tr
              class="lhb-row"
              :class="{ expanded: seats.key === rowKey(r.symbol, r.date) }"
              tabindex="0"
              :aria-expanded="seats.key === rowKey(r.symbol, r.date)"
              @click="toggleSeats(r.symbol, r.date, r.name)"
              @keydown.enter.prevent="toggleSeats(r.symbol, r.date, r.name)"
              @keydown.space.prevent="toggleSeats(r.symbol, r.date, r.name)"
            >
              <td>
                <span class="lhb-caret">{{ seats.key === rowKey(r.symbol, r.date) ? '▾' : '▸' }}</span>
                <span class="lhb-name">{{ r.name }}</span>
                <span class="lhb-code num">{{ r.symbol }}</span>
              </td>
              <td>
                <div class="lhb-bar-wrap">
                  <span
                    class="lhb-bar"
                    :style="{
                      width: (Math.abs(r.net_amount) / maxNet) * 90 + 'px',
                      background: r.net_amount >= 0 ? 'var(--bull)' : 'var(--bear)',
                    }"
                  />
                  <span class="lhb-amt num" :class="tone(r.net_amount)">
                    {{ compactMoney(r.net_amount) }}
                  </span>
                </div>
              </td>
            </tr>

            <tr v-if="seats.key === rowKey(r.symbol, r.date)" class="lhb-seats-row">
              <td colspan="2">
                <div class="seats-head">
                  席位明细
                  <span class="faint">{{ seats.code }} · {{ seats.date }}</span>
                </div>

                <div v-if="seats.loginRequired" class="state-line">{{ LOGIN_REQUIRED_TEXT }}</div>
                <StateLine
                  v-else-if="seats.loading || seats.error"
                  :loading="seats.loading"
                  :error="seats.error"
                />
                <!-- 后端自己带 error 字段的情况(抓取失败), 与 HTTP 层失败分开显示 -->
                <div v-else-if="seats.data?.error" class="state-line error">
                  席位抓取失败: {{ seats.data.error }}
                </div>
                <div
                  v-else-if="!seats.data?.buy.length && !seats.data?.sell.length"
                  class="state-line"
                >
                  该股当日无席位明细
                </div>
                <div v-else class="seats-grid">
                  <div>
                    <div class="flow-col-title bull">▲ 买方席位</div>
                    <div v-for="(s, i) in seats.data.buy" :key="'b' + i" class="seat-row">
                      <span class="seat-dept" :class="{ tagged: !!s.tag }" :title="seatTitle(s)">
                        <span v-if="s.tag" class="seat-flag">🎯</span>{{ s.tag || s.dept }}
                      </span>
                      <span class="seat-amt num bull">买 {{ sideAmount(s, 'buy') }}</span>
                      <span class="seat-net num" :class="tone(s.net)">
                        净 {{ compactMoney(s.net) }}
                      </span>
                    </div>
                    <div v-if="!seats.data.buy.length" class="faint seat-none">无买方席位</div>
                  </div>
                  <div>
                    <div class="flow-col-title bear">▼ 卖方席位</div>
                    <div v-for="(s, i) in seats.data.sell" :key="'s' + i" class="seat-row">
                      <span class="seat-dept" :class="{ tagged: !!s.tag }" :title="seatTitle(s)">
                        <span v-if="s.tag" class="seat-flag">🎯</span>{{ s.tag || s.dept }}
                      </span>
                      <span class="seat-amt num bear">卖 {{ sideAmount(s, 'sell') }}</span>
                      <span class="seat-net num" :class="tone(s.net)">
                        净 {{ compactMoney(s.net) }}
                      </span>
                    </div>
                    <div v-if="!seats.data.sell.length" class="faint seat-none">无卖方席位</div>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>

      <StateLine v-else :empty="true" empty-icon="🐉" empty-text="暂无龙虎榜数据" />
    </div>
    <div v-if="data.items.length > PREVIEW_N" class="pager">
      <button type="button" class="head-btn" :aria-expanded="showAll" @click="showAll = !showAll">
        {{ showAll ? `收起, 只看前 ${PREVIEW_N} 条` : `展开全部 ${data.items.length} 条` }}
      </button>
    </div>

    <LhbReviewModal :state="review" @close="review.open = false" />
    <SeatProfilesModal :state="profiles" @close="profiles.open = false" />
  </div>
</template>
