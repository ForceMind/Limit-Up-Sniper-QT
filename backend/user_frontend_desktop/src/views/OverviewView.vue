<script setup lang="ts">
/**
 * 概览(方案 §3.1): 顶栏 + 一屏内的 KPI 网格, 保持"落地页"定位, 不把别的板块堆进来。
 * KPI 里的"买入信号 N"已按 §3.2 定案换成"今日操作 买 x / 卖 y"(来自用户自己的
 * followed_model.portfolio.today_buys/today_sells, 和账户真正相关)。
 */
import { computed, reactive } from 'vue'
import DailyReviewModal from '@/components/DailyReviewModal.vue'
import DegradedBanner from '@/components/DegradedBanner.vue'
import HistoryNoticeBanner from '@/components/HistoryNoticeBanner.vue'
import LoginRequired from '@/components/LoginRequired.vue'
import PublicSnapshotNote from '@/components/PublicSnapshotNote.vue'
import StateLine from '@/components/StateLine.vue'
import StubBanner from '@/components/StubBanner.vue'
import { apiGet, errText } from '@/api/client'
import { useAuth } from '@/composables/useAuth'
import { useDateLookback } from '@/composables/useDate'
import { useSession } from '@/composables/useSession'
import { useSnapshot } from '@/composables/useSnapshot'
import { isCurrentScopeBlock } from '@/utils/historyNotice'
import { degradedReason, modelDegradedReason } from '@/utils/degraded'
import { readinessLabel } from '@/utils/labels'
import { money, pct, int, shortTime, signedMoney, tone } from '@/utils/format'
import type { DailyReviewResp, DailyReviewState } from '@/api/types'

const { data: snap, loading, error, fromPublic } = useSnapshot()
/** 本页展示的快照块里, 取数失败时要在顶部说明的那几块 */
const PAGE_BLOCKS = ['market_sentiment', 'market_breadth', 'model_readiness', 'jobs'] as const
const session = useSession()
const auth = useAuth()
const { asOf, isHistoryView } = useDateLookback()

const acct = computed(() => snap.value?.trading_account)
const breadth = computed(() => snap.value?.market_breadth)
const sentiment = computed(() => snap.value?.market_sentiment)
const notice = computed(() => snap.value?.history_notice)
/** 「账户总览」读 trading_account, 「大盘概况」读 market_breadth/market_sentiment ——
 *  两块是否"其实是当前值"各查各的, 不共用一个布尔(历史上后端就出现过两块分开生效的情况) */
const acctIsCurrentOnly = computed(() => isCurrentScopeBlock(notice.value, 'trading_account'))
const marketIsCurrentOnly = computed(() =>
  isCurrentScopeBlock(notice.value, 'market_breadth') ||
  isCurrentScopeBlock(notice.value, 'market_sentiment'),
)
/**
 * status_payload.data_date(本地新闻/AI 事件实际同步到的日期)与所选日期(snap.as_of,
 * 不选时后端回今天)不一致 —— 口径与内容照移动端 index.html 第 1383-1384 行(dataDate
 * !== asOf 时的提示), 不是本轮新造的规则。与上面的 HistoryNoticeBanner 是两码事:
 * 那个说"你在看历史日期"; 这个说"哪怕看的是最新/所选日期, 新闻同步本身也落后了",
 * 两者可能同时出现, 也可能只出现一个(比如刚好选了历史日期、当天新闻恰好也齐)。
 */
const dataDateNote = computed(() => {
  const dataDate = snap.value?.status_payload?.data_date || ''
  const viewDate = snap.value?.as_of || ''
  return dataDate && viewDate && dataDate !== viewDate ? { viewDate, dataDate } : null
})

const model = computed(() => snap.value?.followed_model)
const portfolio = computed(() => model.value?.portfolio ?? null)
const sched = computed(() => snap.value?.jobs?.scheduler)
const readiness = computed(() => snap.value?.model_readiness)

const todayBuys = computed(() => portfolio.value?.today_buys?.length ?? null)
const todaySells = computed(() => portfolio.value?.today_sells?.length ?? null)
// 阶段3 起 snapshot.news 有了确切类型(NewsResp), 这里原先的 as 断言可以去掉了
const latestNews = computed(() => snap.value?.news?.items?.[0] ?? null)


const PUBLIC_NEWS_N = 6
const publicNews = computed(() => snap.value?.news?.items?.slice(0, PUBLIC_NEWS_N) ?? [])

/**
 * 今日复盘弹层(功能对等补齐第6批, 入口在"大盘概况"面板头; 展示见 DailyReviewModal.vue)。
 *
 * /api/front/daily_review 需要登录(不在 FRONT_PUBLIC_PATHS 白名单): 未登录或身份未知时
 * 不发请求, 直接打开登录框 —— 判据与行为同 useDiagnose.ts::openDiagnose。
 * as_of 取顶栏所选日期, 没选(最新)时不传, 由后端按今天算。
 * 请求代际: 同 MarketView.vue::openSectorDetail —— 每次打开 +1, 响应回来先核对代际,
 * 关掉再开时上一次还没回来的慢响应不会盖掉这一次的内容。
 */
const review = reactive<DailyReviewState>({ open: false, loading: false, error: '', data: null })
let reviewGen = 0

async function openDailyReview(): Promise<void> {
  if (session.state.value !== 'authenticated') {
    auth.openAuth('login')
    return
  }
  const my = ++reviewGen
  review.open = true
  review.loading = true
  review.error = ''
  review.data = null
  try {
    const r = await apiGet<DailyReviewResp>('/api/front/daily_review', {
      as_of: asOf.value || undefined,
    })
    if (my !== reviewGen) return
    review.data = r
  } catch (e) {
    if (my !== reviewGen) return
    review.error = errText(e)
  } finally {
    if (my === reviewGen) review.loading = false
  }
}
</script>

<template>
  <div class="main-inner">
    <StubBanner />
    <HistoryNoticeBanner :notice="notice" />
    <DegradedBanner :snap="snap" :blocks="PAGE_BLOCKS" />
    <div v-if="dataDateNote" class="stub-banner">
      <b>本地数据尚未同步到 {{ dataDateNote.viewDate }}</b>
      <span>
        当前交易日为 {{ dataDateNote.viewDate }}, 本地新闻/AI 事件最新到 {{ dataDateNote.dataDate }}。
        盘中信号会沿用截至该日可见的最新事件, 直到同步到新的新闻和行情数据。
      </span>
    </div>

    <div class="section-label">
      <h2>账户总览</h2>
      <!-- 数据来源如实写: 未登录时这一页读的是公开快照, 不是 trading_account -->
      <span class="n">
        {{ fromPublic ? 'public_snapshot' : 'trading_account' }} · {{ snap?.as_of || '—' }}
        <span v-if="acctIsCurrentOnly" class="src-tag">当前值, 非所选日期</span>
      </span>
    </div>

    <StateLine :loading="loading && !snap" :error="error" />

    <!-- 未登录: 账户 / 跟随策略 / 今日动作三块在公开快照里只有空壳, 换成登录引导;
         公开字段(新闻 + 下面的大盘概况)照常显示 -->
    <template v-if="snap && fromPublic">
      <PublicSnapshotNote
        page-note="本页的新闻与下方大盘概况(市场情绪 / 大盘宽度)仍是真数据, 与登录后是同一份后端载荷; 账户与跟随策略换成了登录引导。"
      />

      <div class="grid-2">
        <LoginRequired
          title="登录后查看你的账户与跟随策略"
          :items="[
            '总资产 / 可用资金 / 持仓市值',
            '浮动盈亏与已实现盈亏',
            '跟随的模型与今日买卖动作',
          ]"
        />

        <div class="panel">
          <div class="panel-head">
            <h3>最新快讯</h3>
            <span class="tag">公开</span>
            <span class="meta">完整列表见「新闻」页</span>
          </div>
          <div class="panel-body">
            <div v-if="publicNews.length">
              <div v-for="it in publicNews" :key="it.id" class="news-row">
                <div class="news-time num">
                  {{ shortTime(it.time) }}
                  <span class="src">{{ it.source || '—' }}</span>
                </div>
                <div>
                  <div class="news-title">{{ it.title || '—' }}</div>
                </div>
              </div>
            </div>
            <StateLine v-else :empty="true" empty-icon="📰" empty-text="暂无新闻" />
          </div>
        </div>
      </div>
    </template>

    <template v-else-if="snap">
      <div class="kpi-row">
        <div class="kpi-tile">
          <div class="lb">总资产</div>
          <div class="v num">{{ money(acct?.total_asset) }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">可用资金</div>
          <div class="v num">{{ money(acct?.available_cash) }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">持仓市值</div>
          <div class="v num">{{ money(acct?.market_value) }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">浮动盈亏</div>
          <div class="v num" :class="tone(acct?.unrealized_pnl)">
            {{ signedMoney(acct?.unrealized_pnl) }}
          </div>
        </div>
        <div class="kpi-tile">
          <div class="lb">已实现盈亏</div>
          <div class="v num" :class="tone(acct?.realized_pnl)">
            {{ signedMoney(acct?.realized_pnl) }}
          </div>
        </div>
        <div class="kpi-tile">
          <div class="lb">总盈亏</div>

          <div class="v num" :class="tone(acct?.total_pnl)">
            {{ signedMoney(acct?.total_pnl) }}<small class="v-sub">{{ pct(acct?.return_pct) }}</small>
          </div>
        </div>
        <div class="kpi-tile">
          <div class="lb">今日操作</div>
          <div class="v num">
            买 {{ int(todayBuys) }} / 卖 {{ int(todaySells) }}
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>跟随策略</h3>
            <!-- 取数失败时 readiness 是 null, 不能落到"未跟随" -->
            <span class="tag">
              {{
                degradedReason(snap, 'model_readiness')
                  ? '取数失败'
                  : readiness?.status
                    ? readinessLabel(readiness.status)
                    : '未跟随'
              }}
            </span>
            <span class="meta">model_readiness</span>
          </div>
          <div class="panel-body">
            <template v-if="model?.name">
              <div class="detail-title">
                {{ model.name }}
                <span class="faint" style="font-size: 11px">{{ model.id }}</span>
              </div>
              <div class="detail-kv" style="margin-top: 10px">
                <div>
                  <div class="k">资金规模</div>
                  <div class="v num">{{ money(model.params?.account_initial_cash, 0) }}</div>
                </div>
                <div>
                  <div class="k">最大持仓数</div>
                  <div class="v num">{{ int(model.params?.max_positions) }}</div>
                </div>
                <div>
                  <div class="k">回测总收益</div>
                  <div class="v num" :class="tone(model.return_pct)">
                    {{ pct(model.return_pct) }}
                  </div>
                </div>
                <div>
                  <div class="k">实盘累计收益</div>
                  <div class="v num" :class="tone(model.live_metrics?.total_return)">
                    {{
                      model.live_metrics
                        ? pct((model.live_metrics.total_return ?? 0) * 100)
                        : modelDegradedReason(model, 'live_metrics')
                          ? '取数失败'
                          : '—'
                    }}
                  </div>
                </div>
              </div>
            </template>
            <div v-else class="empty-state">
              <div class="big">🎯</div>
              尚未跟随任何模型
              <div v-if="readiness?.next_actions?.length" class="faint" style="margin-top: 6px">
                {{ readiness.next_actions.join(' · ') }}
              </div>
            </div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h3>今日动作摘要</h3>
            <span class="meta">概览只显示摘要, 完整内容进「策略跟随」页</span>
          </div>
          <div class="panel-body">
            <div class="metric-grid">
              <div class="metric-tile">
                <div class="lb">今日买入</div>
                <div class="v num">{{ int(todayBuys) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">今日卖出</div>
                <div class="v num">{{ int(todaySells) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">持仓只数</div>
                <div class="v num">{{ int(portfolio?.n_positions ?? acct?.positions?.length) }}</div>
              </div>
              <div class="metric-tile">
                <div class="lb">交易时段</div>
                <div class="v">{{ sched ? (sched.market_open ? '交易中' : '休市') : '—' }}</div>
              </div>
            </div>
            <div class="faint" style="margin-top: 10px; font-size: 11px">
              最新新闻:
              <template v-if="latestNews">
                {{ latestNews.time }} {{ latestNews.title }}
              </template>
              <template v-else>—</template>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 大盘概况: market_breadth / market_sentiment 在公开快照里是真数据(与登录后同一份),
         所以两种登录态共用这一块, 不进上面任何一个分支 -->
    <div v-if="snap" class="panel">
      <div class="panel-head">
        <h3>大盘概况</h3>
        <span v-if="breadth?.source" class="tag">
          {{ breadth.source === 'realtime' ? '盘中实时' : '日线' }}
        </span>
        <span v-if="marketIsCurrentOnly" class="src-tag">当前值, 非所选日期</span>
        <span class="meta">{{ breadth?.as_of || '—' }}</span>
        <button type="button" class="diag-btn" @click="openDailyReview">
          {{ isHistoryView ? '复盘' : '今日复盘' }}
        </button>
      </div>
      <div class="panel-body">
        <div class="metric-grid">
          <div class="metric-tile">
            <div class="lb">上涨 / 下跌</div>
            <div class="v num">
              <span class="bull">{{ int(breadth?.advance) }}</span> /
              <span class="bear">{{ int(breadth?.decline) }}</span>
            </div>
          </div>
          <div class="metric-tile">
            <div class="lb">涨停 / 跌停</div>
            <div class="v num">
              <span class="bull">{{ int(breadth?.limit_up) }}</span> /
              <span class="bear">{{ int(breadth?.limit_down) }}</span>
            </div>
          </div>
          <div class="metric-tile">
            <div class="lb">强度(上涨占比)</div>
            <div class="v num">{{ breadth?.strength != null ? breadth.strength + '%' : '—' }}</div>
          </div>
          <div class="metric-tile">
            <div class="lb">市场情绪</div>
            <div class="v">
              {{ sentiment?.label || '—' }}
              <small v-if="sentiment?.score != null" class="faint">{{ int(sentiment.score) }}</small>
            </div>
          </div>
        </div>
      </div>
    </div>

    <DailyReviewModal :state="review" @close="review.open = false" />
  </div>
</template>
