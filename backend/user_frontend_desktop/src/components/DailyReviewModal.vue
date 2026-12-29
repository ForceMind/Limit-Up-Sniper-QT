<script setup lang="ts">
/** 复盘弹层展示大盘快照、盘中信号和按日期请求的要闻。 */
import { computed } from 'vue'
import Modal from './Modal.vue'
import StateLine from './StateLine.vue'
import { useDateLookback } from '@/composables/useDate'
import { useSnapshot } from '@/composables/useSnapshot'
import { degradedReason } from '@/utils/degraded'
import { isCurrentScopeBlock } from '@/utils/historyNotice'
import { DASH, int, shortTime } from '@/utils/format'
import { signalEmptyText } from '@/utils/signals'
import type { DailyReviewState } from '@/api/types'

const props = defineProps<{ state: DailyReviewState }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const { data: snap, error: snapErrorRaw } = useSnapshot()
const { asOf, isHistoryView } = useDateLookback()

const breadth = computed(() => snap.value?.market_breadth)
const sentiment = computed(() => snap.value?.market_sentiment)
const recs = computed(() => snap.value?.recommendations)
const sched = computed(() => snap.value?.jobs?.scheduler)
const notice = computed(() => snap.value?.history_notice)
/** 同市场页: 快照没取到时信号块不能说"暂无信号" —— 后端没这么说, 是压根没连上 */
const snapError = computed(() => (snapErrorRaw.value ? `盘面快照 ${snapErrorRaw.value}` : ''))

/** 复盘日期以接口回的 as_of 为准(没传时是服务端的今天); 响应到之前先用所选日期 */
const reviewDate = computed(() => props.state.data?.as_of || asOf.value)
const title = computed(() => {
  if (isHistoryView.value) return `复盘 · ${reviewDate.value}`
  return reviewDate.value ? `今日复盘 · ${reviewDate.value}` : '今日复盘'
})

/** 大盘宽度与市场情绪是两个块, 是否"其实是当前值"各查各的(同 OverviewView 的取舍) */
const currentBlocks = computed(() => {
  const out: string[] = []
  if (isCurrentScopeBlock(notice.value, 'market_breadth')) out.push('大盘宽度')
  if (isCurrentScopeBlock(notice.value, 'market_sentiment')) out.push('市场情绪')
  return out
})

const SIGNAL_N = 12
const signals = computed(() => recs.value?.items ?? [])
const signalEmpty = computed(() => signalEmptyText(recs.value, sched.value, isHistoryView.value))
/** 盘中信号取数失败(快照 degraded_blocks): 不能说"今日无信号" */
const recsError = computed(() => degradedReason(snap.value, 'recommendations'))   // 原因本身已点名是盘中信号
/** 大盘两块取数失败时在块标题上标出来(值会是「—」) */
const marketFailed = computed(() =>
  (['market_breadth', 'market_sentiment'] as const)
    .filter((b) => degradedReason(snap.value, b))
    .map((b) => (b === 'market_breadth' ? '大盘宽度' : '市场情绪')),
)

const news = computed(() => props.state.data?.news ?? [])
/**
 * 复盘当天的新闻只显示 HH:MM。后端按"截至该日"取最近 20 条, 当天不够 20 条时会带上
 * 更早的日子 —— 那几条显示 MM-DD HH:MM, 不让前几天的新闻在"今日复盘"里冒充当天。
 */
function newsTime(t: string): string {
  const s = String(t || '')
  if (s.length < 16) return s || DASH
  return s.slice(0, 10) === reviewDate.value ? s.slice(11, 16) : shortTime(s)
}

function sourceText(src: string | undefined): string {
  if (src === 'realtime') return '盘中实时'
  if (src === 'daily') return '日线'
  return src || ''
}
</script>

<template>
  <Modal :open="state.open" :title="title" :width="720" @close="emit('close')">
    <section class="review-block">
      <div class="review-block-head">
        <h4>大盘</h4>
        <span v-if="sourceText(breadth?.source)" class="tag">{{ sourceText(breadth?.source) }}</span>
        <span v-for="b in currentBlocks" :key="b" class="src-tag">{{ b }} · 当前值, 非所选日期</span>
        <span v-for="b in marketFailed" :key="'f-' + b" class="src-tag error-tag">{{ b }} · 取数失败</span>
        <span class="meta num">{{ breadth?.as_of || DASH }}</span>
      </div>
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
          <div class="v num">{{ breadth?.strength != null ? breadth.strength + '%' : DASH }}</div>
        </div>
        <div class="metric-tile">
          <div class="lb">市场情绪</div>
          <div class="v">
            {{ sentiment?.label || DASH }}
            <small v-if="sentiment?.score != null" class="faint">{{ int(sentiment.score) }}</small>
          </div>
        </div>
      </div>
    </section>

    <section class="review-block">
      <div class="review-block-head">
        <h4>盘中信号</h4>
        <span v-if="signals.length" class="faint">{{ signals.length }} 条</span>
        <span class="meta">平台级候选池, 与你跟随的模型无关</span>
      </div>
      <template v-if="signals.length">
        <div v-for="(r, i) in signals.slice(0, SIGNAL_N)" :key="r.code || i" class="deal-row">
          <span>
            <span class="pos-name">{{ r.name || r.code }}</span>
            <span class="pos-code num">{{ r.code }}</span>
            <span v-if="r.event_type" class="src-tag">{{ r.event_type }}</span>
          </span>
          <span>
            <span class="faint">评分</span>
            <b class="num" style="margin-left: 4px">{{ int(r.buy_score) }}</b>
          </span>
        </div>
        <div v-if="signals.length > SIGNAL_N" class="faint review-more">
          共 {{ signals.length }} 条, 这里只列前 {{ SIGNAL_N }} 条, 完整列表见「市场」页
        </div>
      </template>
      <StateLine v-else-if="snapError || recsError" :error="snapError || recsError" />
      <StateLine v-else :empty="true" empty-icon="📡" :empty-text="signalEmpty" />
    </section>

    <section class="review-block">
      <div class="review-block-head">
        <h4>要闻</h4>
        <span v-if="news.length" class="faint">{{ news.length }} 条</span>
        <span class="meta">截至复盘日的最新 20 条</span>
      </div>
      <StateLine v-if="state.loading || state.error" :loading="state.loading" :error="state.error" />
      <div v-else-if="news.length">
        <div v-for="it in news" :key="it.id" class="news-row">
          <div class="news-time num">
            {{ newsTime(it.time) }}
            <span class="src">{{ it.source || DASH }}</span>
          </div>
          <div class="news-title">{{ it.title || DASH }}</div>
        </div>
      </div>
      <StateLine v-else :empty="true" empty-icon="📰" empty-text="该日暂无要闻" />
    </section>
  </Modal>
</template>
