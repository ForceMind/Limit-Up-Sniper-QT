<script setup lang="ts">

import { computed, ref, watch } from 'vue'
import ClosedPositionsPanel from '@/components/ClosedPositionsPanel.vue'
import DailyPnlCalendar from '@/components/DailyPnlCalendar.vue'
import DealsPanel from '@/components/DealsPanel.vue'
import HistoryNoticeBanner from '@/components/HistoryNoticeBanner.vue'
import LoginRequired from '@/components/LoginRequired.vue'
import MinuteChart from '@/components/MinuteChart.vue'
import OrdersPanel from '@/components/OrdersPanel.vue'
import PublicSnapshotNote from '@/components/PublicSnapshotNote.vue'
import RiskRejectionsPanel from '@/components/RiskRejectionsPanel.vue'
import StateLine from '@/components/StateLine.vue'
import StubBanner from '@/components/StubBanner.vue'
import { apiGet, errText } from '@/api/client'
import { useDiagnose } from '@/composables/useDiagnose'
import { useSnapshot } from '@/composables/useSnapshot'
import { isCurrentScopeBlock } from '@/utils/historyNotice'
import { DASH, money, num, pct, int, signedMoney, tone } from '@/utils/format'
import type { MinuteMark, MinuteRow, PositionRow, StockMinuteResp } from '@/api/types'

const { data: snap, loading, error, fromPublic } = useSnapshot()
const { openDiagnose } = useDiagnose()

const acct = computed(() => snap.value?.trading_account)
const positions = computed<PositionRow[]>(() => acct.value?.positions ?? [])
const deals = computed(() => acct.value?.deals ?? [])
const notice = computed(() => snap.value?.history_notice)
/** 本页全部内容(持仓/成交/已清仓/委托/风控拒单)都来自 trading_account 这一个块, 只需要查它一个 */
const acctIsCurrentOnly = computed(() => isCurrentScopeBlock(notice.value, 'trading_account'))

const selectedCode = ref('')
watch(
  positions,
  (rows) => {
    if (!selectedCode.value && rows.length) selectedCode.value = rows[0].code
  },
  { immediate: true },
)
const selected = computed(() => positions.value.find((p) => p.code === selectedCode.value) ?? null)

/** 仓位占比 = 该行市值 / 全部持仓市值(不含现金) —— 分母为 0 时不画条, 不除零 */
const totalMv = computed(() => positions.value.reduce((s, p) => s + (p.market_value || 0), 0))
function weight(p: PositionRow): number {
  return totalMv.value > 0 ? ((p.market_value || 0) / totalMv.value) * 100 : 0
}

/** 该标的的成交历史(从账户成交里筛, 后端已按 400 笔窗口截断, 截断标记见 trades_truncated) */
const selectedDeals = computed(() =>
  selectedCode.value ? deals.value.filter((d) => d.code === selectedCode.value) : [],
)

// —— 分时联动(阶段1) ————————————————————————————————————
// 请求日期用快照的 as_of(数据截止日)。**不写死"今天"**: 周末/节假日打开页面时
// 今天根本没有分钟K, 而 as_of 是后端自己认的这份数据属于哪一天。
// 后端对"请求日没有分钟K"会回退到该标的最近一个有数据的日期, 并在响应里回
// 真实的 date —— 界面显示的是响应里的 date, 不是我们请求的那个(见 types.ts 说明)。
const minuteReqDate = computed(() => snap.value?.as_of ?? '')

interface MinuteState {
  loading: boolean
  error: string
  /** 后端实际返回的日期 */
  date: string
  rows: MinuteRow[]
}

/** 按 code+请求日期缓存, 来回点行不重复打接口(移动端 dealCharts 是同样的做法) */
const minuteCache = ref<Record<string, MinuteState>>({})
const minuteKey = computed(() =>
  selectedCode.value ? `${selectedCode.value}|${minuteReqDate.value}` : '',
)
const minute = computed<MinuteState | null>(() =>
  minuteKey.value ? (minuteCache.value[minuteKey.value] ?? null) : null,
)

async function loadMinute(code: string, reqDate: string) {
  const key = `${code}|${reqDate}`
  if (!code || minuteCache.value[key]) return // 已在缓存里(含正在加载中的那份)
  minuteCache.value[key] = { loading: true, error: '', date: '', rows: [] }
  try {
    const res = await apiGet<StockMinuteResp>('/api/quant/stock_minute', {
      code,
      date: reqDate || undefined,
    })
    minuteCache.value[key] = {
      loading: false,
      error: '',
      date: res.date || '',
      rows: res.rows ?? [],
    }
  } catch (e) {
    // 失败就说失败: 不回退成空数组冒充"这天没有行情"(铁律2)
    minuteCache.value[key] = { loading: false, error: errText(e), date: '', rows: [] }
  }
}

watch(
  [selectedCode, minuteReqDate],
  ([code, d]) => {
    if (code) void loadMinute(code, d)
  },
  { immediate: true },
)

/** 买卖点: 只取**分时图这一天**的成交, 别的日子的成交标上去就是错的位置 */
const minuteMarks = computed<MinuteMark[]>(() => {
  const day = minute.value?.date
  if (!day) return []
  return selectedDeals.value
    .filter((d) => d.date === day && d.time)
    .map((d) => ({ t: String(d.time).slice(0, 5), side: d.side, price: d.price }))
})

/** 请求的日期和后端实际给的日期不一致时要说出来, 不让人以为看的是 as_of 当天 */
const minuteDateShifted = computed(
  () => !!minute.value?.date && !!minuteReqDate.value && minute.value.date !== minuteReqDate.value,
)

// —— 子页签(功能对等补齐第4批): 成交/已清仓/委托/风控拒单各自一个组件 ——————————
// 第6批加「每日复盘」(按买入日归集的盈亏月历, DailyPnlCalendar), 计数 = 有买入的天数。
type SubTab = 'positions' | 'deals' | 'closed' | 'orders' | 'risk' | 'daily'
const subTab = ref<SubTab>('positions')

const closedPositions = computed(() => acct.value?.closed_positions ?? [])
const orders = computed(() => acct.value?.orders ?? [])
const riskRejections = computed(() => acct.value?.risk_rejections ?? [])
/** 拒单读取失败的原因(账户 degraded_blocks); 空串 = 没失败 */
const riskError = computed(
  () => acct.value?.degraded_blocks?.find((d) => d.block === 'risk_rejections')?.reason ?? '',
)
const planHistory = computed(() => acct.value?.plan_history ?? [])

const subTabs = computed<Array<{ key: SubTab; label: string; count: number }>>(() => [
  { key: 'positions', label: '持仓', count: positions.value.length },
  { key: 'deals', label: '成交', count: deals.value.length },
  { key: 'closed', label: '已清仓', count: closedPositions.value.length },
  { key: 'orders', label: '委托', count: orders.value.length },
  { key: 'risk', label: '风控拒单', count: riskRejections.value.length },
  { key: 'daily', label: '每日复盘', count: planHistory.value.length },
])
</script>

<template>
  <div class="main-inner">
    <StubBanner />
    <HistoryNoticeBanner :notice="notice" />

    <div class="section-label">
      <h2>持仓 · 交割</h2>
      <span class="n">
        {{ fromPublic ? 'public_snapshot(无持仓字段)' : 'trading_account' }}
        <span v-if="acctIsCurrentOnly" class="src-tag">当前值, 非所选日期</span>
      </span>
    </div>

    <StateLine :loading="loading && !snap" :error="error" />

    <!-- 未登录: 公开快照的 trading_account 是空壳(各数组都是空), 整页没有
         任何可展示的内容。渲染它会变成"持仓 0 只 · 市值 0.00""还没有成交记录" ——
         那是在替用户回答一个后端根本没回答的问题。 -->
    <template v-if="snap && fromPublic">
      <PublicSnapshotNote
        page-note="本页全部内容来自 trading_account, 公开快照里这个块是空壳, 所以这里没有任何可展示的数据。"
      />
      <LoginRequired
        title="登录后查看持仓与交割"
        :items="[
          '持仓明细与仓位占比',
          '标的分时走势与买卖点',
          '成交、已清仓、委托与风控拒单记录',
        ]"
      />
    </template>

    <template v-else-if="snap">
      <div class="subtab-row">
        <button
          v-for="t in subTabs"
          :key="t.key"
          type="button"
          class="subtab-btn"
          :class="{ active: subTab === t.key }"
          @click="subTab = t.key"
        >
          {{ t.label }}<span class="n">{{ t.count }}</span>
        </button>
      </div>

      <template v-if="subTab === 'positions'">
        <div class="split">
          <div class="panel">
            <div class="panel-head">
              <h3>持仓明细</h3>
              <span class="meta">{{ positions.length }} 只 · 市值 {{ money(totalMv) }}</span>
            </div>
            <div class="panel-body tight">
              <table v-if="positions.length" class="data-table">
                <thead>
                  <tr>
                    <th>证券</th>
                    <th>持仓</th>
                    <th>成本</th>
                    <th>现价</th>
                    <th>市值</th>
                    <th>浮盈亏</th>
                  </tr>
                </thead>
                <tbody>
                  <!-- 行是可点的(切右侧详情+分时), 所以也要能用键盘进入并选中 —— 只有
                       鼠标能用的"可点行"在 PC 端是个真实缺口 -->
                  <tr
                    v-for="p in positions"
                    :key="p.code"
                    :class="{ selected: p.code === selectedCode }"
                    tabindex="0"
                    @click="selectedCode = p.code"
                    @keydown.enter.prevent="selectedCode = p.code"
                    @keydown.space.prevent="selectedCode = p.code"
                  >
                    <td>
                      <span class="pos-name">{{ p.name || p.code }}</span>
                      <span class="pos-code num">{{ p.code }}</span>
                      <div class="weight-bar">
                        <div class="weight-fill" :style="{ width: weight(p).toFixed(1) + '%' }" />
                      </div>
                    </td>
                    <td class="num">
                      {{ int(p.qty) }}
                      <span v-if="p.frozen_qty" class="faint">(冻{{ p.frozen_qty }})</span>
                    </td>
                    <td class="num">{{ num(p.cost_price, 3) }}</td>
                    <td class="num">{{ p.priced === false ? DASH : num(p.last_price, 3) }}</td>
                    <td class="num">{{ money(p.market_value) }}</td>
                    <td class="num" :class="tone(p.pnl)">
                      <template v-if="p.priced === false">{{ DASH }}</template>
                      <template v-else>
                        {{ signedMoney(p.pnl) }}
                        <span class="faint">{{ pct(p.pnl_pct) }}</span>
                      </template>
                    </td>
                  </tr>
                </tbody>
              </table>
              <StateLine v-else :empty="true" empty-icon="📄" empty-text="当前没有持仓" />
            </div>
          </div>

          <div class="panel">
            <div class="panel-head">
              <h3>标的详情</h3>
              <!-- 不写"点左侧行切换": ≤1300px 时 .split 塌成一列, 持仓表在**上方**,
                   那句话就成了假的 -->
              <span class="meta">点持仓行切换</span>
            </div>
            <div class="panel-body">
              <div v-if="selected" class="detail-card">
                <div class="detail-title">
                  {{ selected.name || selected.code }}
                  <span class="faint num" style="font-size: 11px">{{ selected.code }}</span>
                  <button
                    type="button"
                    class="diag-btn"
                    style="margin-left: auto"
                    @click="openDiagnose(selected.code, selected.name)"
                  >
                    AI 诊断
                  </button>
                </div>
                <div class="detail-kv">
                  <div>
                    <div class="k">持仓 / 可卖</div>
                    <div class="v num">{{ int(selected.qty) }} / {{ int(selected.available_qty) }}</div>
                  </div>
                  <div>
                    <div class="k">建仓日</div>
                    <div class="v num">{{ selected.entry_date || DASH }}</div>
                  </div>
                  <div>
                    <div class="k">成本价</div>
                    <div class="v num">{{ num(selected.cost_price, 3) }}</div>
                  </div>
                  <div>
                    <div class="k">现价</div>
                    <div class="v num">
                      {{ selected.priced === false ? DASH : num(selected.last_price, 3) }}
                      <span v-if="selected.priced === false" class="src-tag">缺价</span>
                    </div>
                  </div>
                  <div>
                    <div class="k">市值</div>
                    <div class="v num">{{ money(selected.market_value) }}</div>
                  </div>
                  <div>
                    <div class="k">浮动盈亏</div>
                    <div class="v num" :class="tone(selected.pnl)">
                      {{ selected.priced === false ? DASH : signedMoney(selected.pnl) }}
                    </div>
                  </div>
                </div>

                <div>
                  <div class="flow-col-title" style="color: var(--text-2)">
                    分时走势
                    <span v-if="minute?.date" class="faint num" style="font-weight: 500">
                      {{ minute.date }}
                    </span>
                    <span v-if="minuteDateShifted" class="src-tag">
                      请求 {{ minuteReqDate }} 无分钟K, 回退至此日
                    </span>
                  </div>
                  <div v-if="minute?.loading" class="state-line" style="padding: 12px 0">
                    分时加载中…
                  </div>
                  <div v-else-if="minute?.error" class="state-line error">
                    分时取数失败: {{ minute.error }}
                  </div>
                  <MinuteChart
                    v-else-if="minute?.rows?.length"
                    :rows="minute.rows"
                    :marks="minuteMarks"
                    :height="150"
                  />
                  <div v-else-if="minute" class="faint" style="font-size: 11px">
                    该标的没有可用的分钟K(接口返回 0 根)
                  </div>
                </div>

                <div>
                  <div class="flow-col-title" style="color: var(--text-2)">该标的成交</div>
                  <div v-if="selectedDeals.length">
                    <div v-for="d in selectedDeals.slice(0, 8)" :key="d.deal_id" class="deal-row">
                      <span>
                        <b>{{ d.direction || d.side }}</b>
                        <span class="faint num" style="margin-left: 6px">{{ d.date }}</span>
                      </span>
                      <span class="num">{{ int(d.qty) }} @ {{ num(d.price, 3) }}</span>
                    </div>
                  </div>
                  <div v-else class="faint" style="font-size: 11px">窗口内无该标的成交记录</div>
                </div>
              </div>
              <StateLine v-else :empty="true" empty-text="左侧选一只标的" />
            </div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3>最近成交</h3>
            <span v-if="acct?.trades_truncated" class="tag">
              仅最近 {{ acct.trades_cap }} 笔
            </span>
            <span class="meta">今日 {{ acct?.today_deals?.length ?? 0 }} 笔 · 合计 {{ deals.length }} 笔</span>
          </div>
          <div class="panel-body">
            <template v-if="deals.length">
              <div v-for="d in deals.slice(0, 15)" :key="d.deal_id" class="deal-row">
                <span>
                  <b :class="String(d.side).toUpperCase() === 'SELL' ? 'bear' : 'bull'">
                    {{ d.direction || d.side }}
                  </b>
                  <span style="margin-left: 8px">{{ d.name || d.code }}</span>
                  <span class="pos-code num">{{ d.code }}</span>
                  <span v-if="d.reason" class="reason" style="margin-left: 8px">{{ d.reason }}</span>
                </span>
                <span class="num">
                  {{ int(d.qty) }} @ {{ num(d.price, 3) }}
                  <!-- 卖出才有已实现盈亏; 恰好为 0 也要显示(不能用真假判断把 0 吞掉) -->
                  <span
                    v-if="String(d.side).toUpperCase() === 'SELL' && d.realized_pnl != null"
                    :class="tone(d.realized_pnl)"
                    style="margin-left: 8px"
                  >
                    {{ signedMoney(d.realized_pnl) }}
                  </span>
                  <span class="faint" style="margin-left: 8px">{{ d.date }}</span>
                </span>
              </div>
            </template>
            <StateLine v-else :empty="true" empty-icon="🧾" empty-text="还没有成交记录" />
          </div>
        </div>
      </template>

      <!-- KeepAlive: 切页签再切回来, 筛选条件/页码/已展开的分时都还在 -->
      <KeepAlive v-else>
        <DealsPanel
          v-if="subTab === 'deals'"
          :today-deals="acct?.today_deals ?? []"
          :history-deals="acct?.history_deals ?? []"
          :truncated="!!acct?.trades_truncated"
          :cap="acct?.trades_cap"
        />
        <ClosedPositionsPanel v-else-if="subTab === 'closed'" :rows="closedPositions" />
        <OrdersPanel v-else-if="subTab === 'orders'" :rows="orders" />
        <RiskRejectionsPanel v-else-if="subTab === 'risk'" :rows="riskRejections" :error="riskError" />
        <DailyPnlCalendar
          v-else-if="subTab === 'daily'"
          :days="planHistory"
          :truncated="!!acct?.trades_truncated"
          :cap="acct?.trades_cap"
        />
      </KeepAlive>
    </template>
  </div>
</template>
