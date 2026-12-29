<script setup lang="ts">
/** 策略跟随、今日操作、历史记录和绩效。 */
import { computed, onMounted } from 'vue'
import EquityCurveChart from '@/components/EquityCurveChart.vue'
import DegradedBanner from '@/components/DegradedBanner.vue'
import HistoryNoticeBanner from '@/components/HistoryNoticeBanner.vue'
import LoginRequired from '@/components/LoginRequired.vue'
import ModelLeaderboard from '@/components/ModelLeaderboard.vue'
import PublicSnapshotNote from '@/components/PublicSnapshotNote.vue'
import StateLine from '@/components/StateLine.vue'
import StubBanner from '@/components/StubBanner.vue'
import { apiGet } from '@/api/client'
import { useAsync } from '@/composables/useAsync'
import { useSnapshot } from '@/composables/useSnapshot'
import { equityPoints } from '@/utils/equity'
import { degradedReason, modelDegradedReason } from '@/utils/degraded'
import { readinessLabel } from '@/utils/labels'
import { DASH, drawdown, money, num, pct, int, ratioPct, signedMoney, tone } from '@/utils/format'
import type { CalendarInfo, ModelActions } from '@/api/types'

const { data: snap, loading, error, fromPublic } = useSnapshot()
const notice = computed(() => snap.value?.history_notice)
// 解构出来用: 模板里顶层 ref 会自动解包, 不用到处写 .value
const { data: cal, load: loadCal } = useAsync<CalendarInfo>(() =>
  apiGet<CalendarInfo>('/api/quant/calendar'),
)
const {
  data: acts,
  loading: actsLoading,
  error: actsError,
  load: loadActs,
} = useAsync<ModelActions>(() => apiGet<ModelActions>('/api/front/model_actions'))
/**
 * 这两个请求仍然无条件发, 包括未登录时(/api/front/model_actions 不在 FRONT_PUBLIC_PATHS
 * 里, 未登录必然 401)。**有意为之**: 要跳过它就得先等 useSnapshot 判出登录态, 那会把
 * 已登录用户的操作记录推迟到快照回来之后 —— 本轮的约束是已登录路径行为一点不变。
 * 代价是未登录时多一次注定 401 的请求, 它的结果不进任何渲染(下面整页走登录引导)。
 */
onMounted(() => {
  void loadCal()
  void loadActs()
})

const model = computed(() => snap.value?.followed_model)
const portfolio = computed(() => model.value?.portfolio ?? null)
const live = computed(() => model.value?.live_metrics ?? null)
const readiness = computed(() => snap.value?.model_readiness)

const buys = computed(() => portfolio.value?.today_buys ?? [])
const sells = computed(() => portfolio.value?.today_sells ?? [])
const isPortfolioKind = computed(() => portfolio.value?.kind === 'portfolio')

/** 「今日操作」的空态原因。⚠️ 时刻比较用的是**浏览器本地时间**, 服务端在 UTC+8;
 *  阶段1 若要严谨应由后端给一个 server_time 字段, 这里先如实标注这个前提。 */
const todayState = computed<{ kind: 'list' | 'note'; text: string }>(() => {
  if (buys.value.length || sells.value.length) return { kind: 'list', text: '' }
  // 持仓块取数失败时买卖列表是空的, 但不能说"今日无买卖/无调仓"
  const pf = modelDegradedReason(model.value, 'portfolio')
  if (pf) return { kind: 'note', text: `取数失败: ${pf}, 今日操作暂时无法显示` }
  const c = cal.value
  if (!c) return { kind: 'note', text: '交易日历加载中…' }
  if (!c.is_trading_day) {
    return { kind: 'note', text: `非交易日 · 下一交易日 ${c.next_trading_day}` }
  }
  const hhmm = new Date().toTimeString().slice(0, 5)
  const rebalanceAt = portfolio.value?.rebalance_at
  if (isPortfolioKind.value && rebalanceAt && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(rebalanceAt) && hhmm < rebalanceAt) {
    return { kind: 'note', text: `尚未到调仓时间(每交易日 ${rebalanceAt})` }
  }
  const n = portfolio.value?.n_positions
  return {
    kind: 'note',
    text: isPortfolioKind.value
      ? `今日无调仓${n != null ? `(组合保持 ${n} 只)` : ''}`
      : '今日无买卖',
  }
})

// —— 资金曲线(阶段1) ——————————————————————————————————————
// 口径与移动端同一份(utils/equity.ts 里逐条复刻了 equityPoints), 这里只做取数与文案。
const histDeals = computed(() => snap.value?.trading_account?.history_deals ?? [])
const eqPoints = computed(() => equityPoints(histDeals.value))
/** 计入曲线的成交笔数(总点数减去首点「起点」哨兵) */
const eqCounted = computed(() => Math.max(0, eqPoints.value.length - 1))
/** 被 excluded_from_stats 剔除的笔数 —— 显式报出来, 不让"少了几笔"变成静默行为 */
const eqExcluded = computed(() => histDeals.value.filter((d) => d.excluded_from_stats).length)
const eqLast = computed<number | null>(() =>
  eqPoints.value.length >= 2 ? eqPoints.value[eqPoints.value.length - 1].value : null,
)
const eqSpan = computed(() =>
  eqPoints.value.length >= 2
    ? `${eqPoints.value[1].label} → ${eqPoints.value[eqPoints.value.length - 1].label}`
    : DASH,
)
</script>

<template>
  <div class="main-inner">
    <StubBanner />
    <HistoryNoticeBanner :notice="notice" />
    <DegradedBanner :snap="snap" :blocks="['model_readiness']" />

    <StateLine :loading="loading && !snap" :error="error" />

    <!-- 未登录: 公开快照的 followed_model 是 {}, 整页(模型卡 / 今日操作 / 操作记录 /
         实盘指标 / 资金曲线)没有一块有数据。照渲染会显示"尚未跟随任何模型" ——
         那是关于账户的陈述, 而后端只是没给未登录用户看, 两件事不能长成一句话。 -->
    <template v-if="snap && fromPublic">
      <PublicSnapshotNote
        page-note="本页全部内容来自 followed_model, 公开快照里它是空对象, 所以这里没有任何可展示的数据。"
      />
      <LoginRequired
        title="登录后查看策略跟随"
        :items="[
          '跟随的模型与实盘累计收益',
          '今日买卖动作与操作记录',
          '实盘 / 回测指标与跟踪曲线',
        ]"
      />
    </template>

    <template v-else-if="snap">
      <div v-if="model?.name" class="model-card">
        <div style="flex: 1">
          <span class="badge">
            {{
              degradedReason(snap, 'model_readiness')
                ? '取数失败'
                : readinessLabel(readiness?.status || model.quality?.status) || '—'
            }}
          </span>
          <div class="name">{{ model.name }}</div>
          <div class="sub">
            {{ model.params?.strategy_id || '—' }} · 最大持仓 {{ int(model.params?.max_positions) }} ·
            资金规模 {{ money(model.params?.account_initial_cash, 0) }}
          </div>
        </div>
        <div class="metric">
          <div class="v">
            {{ live ? pct(live.total_return * 100) : modelDegradedReason(model, 'live_metrics') ? '取数失败' : DASH }}
          </div>
          <div class="lb">实盘累计收益(跟踪以来)</div>
        </div>
      </div>
      <div v-else class="panel">
        <div class="panel-body">
          <StateLine :empty="true" empty-icon="🎯" empty-text="尚未跟随任何模型" />
        </div>
      </div>

      <ModelLeaderboard />

      <div class="panel">
        <div class="panel-head">
          <h3>今日操作</h3>
          <span class="tag">{{ isPortfolioKind ? '组合调仓' : '逐笔买卖' }}</span>
          <span class="meta">原「买入计划」内容并入于此</span>
        </div>
        <div class="panel-body">
          <template v-if="todayState.kind === 'list'">
            <div class="grid-2">
              <div>
                <div class="flow-col-title bull">▲ 今日买入 {{ buys.length }}</div>
                <div v-for="(t, i) in buys" :key="'b' + i" class="deal-row">
                  <span>
                    {{ t.name || t.code }}
                    <span class="pos-code num">{{ t.code }}</span>
                    <span v-if="t.reason" class="reason" style="margin-left: 6px">{{ t.reason }}</span>
                  </span>
                  <span class="num">{{ num(t.price, 3) }}</span>
                </div>
                <div v-if="!buys.length" class="faint" style="font-size: 11px">无</div>
              </div>
              <div>
                <div class="flow-col-title bear">▼ 今日卖出 {{ sells.length }}</div>
                <div v-for="(t, i) in sells" :key="'s' + i" class="deal-row">
                  <span>
                    {{ t.name || t.code }}
                    <span class="pos-code num">{{ t.code }}</span>
                    <span v-if="t.reason" class="reason" style="margin-left: 6px">{{ t.reason }}</span>
                  </span>
                  <span class="num">{{ num(t.price, 3) }}</span>
                </div>
                <div v-if="!sells.length" class="faint" style="font-size: 11px">无</div>
              </div>
            </div>
          </template>
          <div v-else class="empty-state">
            <div class="big">🗓</div>
            {{ todayState.text }}
            <div class="faint" style="margin-top: 6px; font-size: 11px">
              当前视图展示模型接入方提供的当日交易计划。
            </div>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h3>操作记录</h3>
          <span class="meta">
            /api/front/model_actions{{ acts?.model_name ? ' · ' + acts.model_name : '' }}
          </span>
        </div>
        <div class="panel-body">
          <!-- 部分失败: 列表照常显示, 但要说清可能混进已冲正的误卖 -->
          <div
            v-for="d in acts?.degraded_blocks ?? []"
            :key="d.block"
            class="state-line error"
            style="padding: 8px 10px; margin-bottom: 8px"
          >
            {{ d.reason }}
          </div>
          <StateLine
            :loading="actsLoading"
            :error="actsError"
            :empty="!actsLoading && !actsError && !acts?.items?.length"
            empty-text="模型产生买卖后, 这里会显示操作和原因"
          />
          <div
            v-for="(a, i) in acts?.items?.slice(0, 12) ?? []"
            :key="a.action_id || i"
            class="deal-row"
          >
            <span>
              <b :class="String(a.side).toUpperCase().includes('S') ? 'bear' : 'bull'">
                {{ String(a.side).toUpperCase().includes('S') ? '卖出' : '买入' }}
              </b>
              <span style="margin-left: 8px">{{ a.name || a.code }}</span>
              <span class="pos-code num">{{ a.code }}</span>
              <span v-if="a.reason" class="reason" style="margin-left: 8px">{{ a.reason }}</span>
            </span>
            <span class="num">
              {{ int(a.qty) }} @ {{ num(a.price, 3) }}
              <span class="faint" style="margin-left: 8px">{{ a.date }}</span>
            </span>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>实盘指标</h3>
            <span class="meta">live_metrics · 跟踪以来</span>
          </div>
          <div class="panel-body">
            <div v-if="live" class="metric-grid">
              <div class="metric-tile">
                <div class="lb">累计收益</div>
                <div class="v num" :class="tone(live.total_return)">{{ pct(live.total_return * 100) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">已实现盈亏</div>
                <div class="v num" :class="tone(live.realized_pnl)">{{ signedMoney(live.realized_pnl) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">胜率 / 完成单</div>
                <div class="v num">{{ ratioPct(live.win_rate) }} · {{ int(live.n_trades) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">最大回撤</div>
                <div class="v num">{{ drawdown(live.max_drawdown) }}</div>
              </div>
            </div>
            <StateLine v-else-if="modelDegradedReason(model, 'live_metrics')" :error="modelDegradedReason(model, 'live_metrics')" />
            <StateLine v-else :empty="true" empty-text="还没有实盘交割, 无实盘指标" />
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3>回测指标</h3>
            <span class="meta">{{ model?.quality?.backtest_note || 'metrics · 训练窗口' }}</span>
          </div>
          <div class="panel-body">
            <div v-if="model?.metrics" class="metric-grid">
              <div class="metric-tile">
                <div class="lb">总收益</div>
                <div class="v num" :class="tone(model.metrics.total_return)">
                  {{ model.metrics.total_return != null ? pct(model.metrics.total_return * 100) : DASH }}
                </div>
              </div>
              <div class="metric-tile">
                <div class="lb">夏普</div>
                <div class="v num">{{ num(model.metrics.sharpe) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">最大回撤</div>
                <div class="v num">{{ drawdown(model.metrics.max_drawdown) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">DSR</div>
                <div class="v num">
                  <!-- dsr_evaluated 三态: null=没算过, 不许把 0.0 显示成"算过且为0" -->
                  {{ model.metrics.dsr_evaluated === null ? '未评估' : num(model.metrics.dsr) }}
                </div>
              </div>
            </div>
            <StateLine v-else :empty="true" empty-text="无回测指标" />
          </div>
        </div>
      </div>

      <!-- 标题用「跟踪表现 · 累计已实现盈亏」而不是 design_reference.html 里写的
           「逐日净值」: 这条线是 history_deals 逐笔累加 realized_pnl, 横轴是成交笔次
           不是日历日, 也不含浮动盈亏 —— 移动端同一份数据的标题就是这个。 -->
      <div class="panel">
        <div class="panel-head">
          <h3>跟踪表现 · 累计已实现盈亏</h3>
          <span class="tag">逐笔累加</span>
          <span class="meta">
            history_deals · 计入 {{ eqCounted }} 笔<template v-if="eqExcluded">
              · 剔除 {{ eqExcluded }} 笔冲正记录</template>
          </span>
        </div>
        <div class="panel-body">
          <template v-if="eqPoints.length >= 2">
            <div class="chart-caption">
              <span class="v num" :class="tone(eqLast)">{{ signedMoney(eqLast) }}</span>
              <span class="lb">最新累计</span>
              <span class="meta num">{{ eqSpan }}</span>
            </div>
            <EquityCurveChart :points="eqPoints" :height="240" />
            <div class="chart-foot">
              零轴为虚线参考线; 不含持仓浮动盈亏(那部分看上面「实盘指标」的浮盈亏)。
            </div>
          </template>
          <StateLine
            v-else
            :empty="true"
            empty-icon="📈"
            empty-text="还没有产生已实现盈亏的历史成交, 曲线暂时画不出来"
          />
        </div>
      </div>
    </template>
  </div>
</template>
