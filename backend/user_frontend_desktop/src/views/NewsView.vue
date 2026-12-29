<script setup lang="ts">
/**
 * 新闻(方案 §3.6)。
 *
 * §3.6 原文是"现有实现已够用, **本次不动**", 阶段0 据此只放了个占位页。这个理解在
 * 阶段3 复核时被推翻: UA 分流是**整页级**的(桌面 UA 访问 / 直接拿本工程的构建产物,
 * 不会退回移动端 HTML), 移动端 index.html 里那套新闻列表桌面用户根本看不到。所以
 * "不动"只能是"不重新设计 UI / 不改交互口径", 不是"不实现" —— 保持占位就等于桌面版
 * 上线后这个一级入口是空页。
 *
 * 本页因此是**复刻**而不是再设计: 信息结构、筛选口径、字段取法一律照移动端
 * (index.html 的 mobileEventList / filteredMobileEventList / 新闻表格三处), 表现层
 * 换成本工程既有的 panel / chip / head-btn 等类, 不新造视觉语言。
 *
 * 与移动端的两处**有意**差异, 都写在下面对应位置:
 *   1. 事件列表不截断(移动端截 12 条, 那是手机一屏的取舍)
 *   2. 「高影响」无命中时的回退会显式说明(移动端是静默回退)
 */
import { computed, ref } from 'vue'
import StateLine from '@/components/StateLine.vue'
import StubBanner from '@/components/StubBanner.vue'
import { useNews } from '@/composables/useNews'
import { shortTime } from '@/utils/format'
import type { NewsEvent, NewsItem } from '@/api/types'

const { data: news, loading, error, load } = useNews()

const feed = computed(() => news.value?.feed ?? null)
const items = computed<NewsItem[]>(() => feed.value?.items ?? [])

/**
 * 事件流排序: 照移动端 mobileEventList —— 按 impact_score 降序。
 * impact_score 后端只发 80/55 两档, 而 Array.prototype.sort 在现代引擎里是稳定的,
 * 所以同档内仍保持后端给的时间倒序。这是"高影响优先 + 档内最新优先", 不是打乱。
 */
const events = computed<NewsEvent[]>(() =>
  [...(feed.value?.events ?? [])].sort((a, b) => (b.impact_score || 0) - (a.impact_score || 0)),
)

/** 四档筛选 —— 键、顺序、默认值全部照移动端 index.html 的 newsFilter */
type Filter = 'impact' | 'positive' | 'negative' | 'linked'
const FILTERS: Array<{ key: Filter; label: string }> = [
  { key: 'impact', label: '高影响' },
  { key: 'positive', label: '利好' },
  { key: 'negative', label: '利空' },
  { key: 'linked', label: '已关联' },
]
const filter = ref<Filter>('impact')

/** 高影响阈值 70 —— 后端 impact_score 的 80/55 两档与移动端筛选口径, 三处一致 */
const HIGH_IMPACT = 70

const highImpact = computed(() => events.value.filter((e) => (e.impact_score || 0) >= HIGH_IMPACT))
const positive = computed(() => events.value.filter((e) => (e.sentiment || 0) > 0))
const negative = computed(() => events.value.filter((e) => (e.sentiment || 0) < 0))
/** 「已关联」= 挂上了个股(code 或 name 任一非空), 与移动端同判据 */
const linked = computed(() => events.value.filter((e) => e.code || e.name))

/**
 * 「高影响」一条都不达标时回退到全部 —— 这是移动端的既有行为, 保留。
 * 但移动端是**静默**回退: 按钮亮着"高影响", 列表里却是全部事件, 没有任何说明。
 * 这里把回退说出来(下面一行提示), 对应本仓铁律2「静默回退就是撒谎」。
 */
const impactFellBack = computed(() => filter.value === 'impact' && highImpact.value.length === 0)

const filteredEvents = computed<NewsEvent[]>(() => {
  switch (filter.value) {
    case 'positive':
      return positive.value
    case 'negative':
      return negative.value
    case 'linked':
      return linked.value
    default:
      // 移动端: 有高影响就只给高影响, 一条没有才给全部
      return highImpact.value.length ? highImpact.value : events.value
  }
})

/**
 * 摘要行: 后端 items 的 `title` 与 `text` 填的是同一个值, 正文在 `content`。
 * content 与标题相同(短快讯很常见)时不把同一句话印两遍。
 */
function summaryOf(it: NewsItem): string {
  const c = (it.content || '').trim()
  return c && c !== (it.title || '').trim() ? c : ''
}

/** sentiment 是数值(1/-1/0)不是文本 —— 见 types.ts NewsEvent 上的说明 */
function sentiText(v: number): string {
  return v > 0 ? '利好' : v < 0 ? '利空' : '中性'
}
function sentiChip(v: number): string {
  return v > 0 ? 'up' : v < 0 ? 'down' : 'plain'
}
</script>

<template>
  <div class="main-inner">
    <StubBanner :mark="news?.stub" />

    <div class="section-label">
      <h2>新闻</h2>
      <!-- 请求日期与数据日期分开显示: 选了没有当天新闻的历史日期时两者会不同, 下面
           has_requested_date_data 那条横幅再把"为什么不同"说清楚, 这里先让人看见
           "你选的是哪天、实际显示的是哪天" -->
      <span class="n">
        /api/quant/news · 请求 {{ feed?.requested_date || '最新' }} · 数据 {{ feed?.data_date || '—' }}
      </span>
    </div>

    <StateLine :loading="loading && !feed" :error="error" />

    <template v-if="feed">
      <!-- 两条口径说明: 数据从哪来、日期是不是请求的那天。缺一条都会被误读 -->
      <div v-if="news?.fromPublic" class="stub-banner">
        <b>未登录</b>
        <span>
          当前显示公开快照。登录可查看完整新闻。
          /api/front/public_snapshot 的 news 块 —— 与登录后是同一份后端载荷, 只是没有
          as_of / limit 参数可用。
        </span>
      </div>
      <div v-if="!feed.has_requested_date_data" class="stub-banner">
        <b>{{ feed.requested_date || '当前日期' }} 无新闻</b>
        <span>已改为显示最近可用日({{ feed.data_date || '—' }})的数据。</span>
      </div>

      <div class="kpi-row">
        <div class="kpi-tile">
          <div class="lb">当日新闻</div>
          <div class="v num">{{ feed.count }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">本次取回</div>
          <div class="v num">{{ items.length }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">结构化事件</div>
          <div class="v num">{{ events.length }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">高影响</div>
          <div class="v num">{{ highImpact.length }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">利好</div>
          <div class="v num bull">{{ positive.length }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">利空</div>
          <div class="v num bear">{{ negative.length }}</div>
        </div>
        <div class="kpi-tile">
          <div class="lb">已关联个股</div>
          <div class="v num">{{ linked.length }}</div>
        </div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-head">
            <h3>最新快讯</h3>
            <button type="button" class="head-btn" :disabled="loading" @click="load">
              {{ loading ? '刷新中…' : '刷新' }}
            </button>
            <span class="meta">累计入库 {{ feed.total_count ?? '—' }} · 本次上限 200 条</span>
          </div>
          <div class="panel-body">
            <div v-if="items.length" class="news-scroll">
              <div v-for="it in items" :key="it.id" class="news-row">
                <div class="news-time num">
                  {{ shortTime(it.time) }}
                  <span class="src">{{ it.source || '—' }}</span>
                </div>
                <div>
                  <div class="news-title">{{ it.title || '—' }}</div>
                  <div v-if="summaryOf(it)" class="news-sum">{{ summaryOf(it) }}</div>
                  <div v-if="it.source_count > 1" class="tag-line">
                    <span class="src-tag" style="margin-left: 0">
                      多源合并 ×{{ it.source_count }} · {{ it.sources.join(' / ') }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
            <StateLine v-else :empty="true" empty-icon="📰" empty-text="暂无新闻" />
          </div>
        </div>

        <div class="panel">
          <div class="panel-head news-filter-head">
            <h3>AI 结构化事件</h3>
            <button
              v-for="f in FILTERS"
              :key="f.key"
              type="button"
              class="head-btn"
              :class="{ accent: filter === f.key }"
              @click="filter = f.key"
            >
              {{ f.label }}
            </button>
            <span class="meta">{{ filteredEvents.length }} / {{ events.length }} 条</span>
          </div>
          <div class="panel-body">
            <div v-if="impactFellBack" class="faint" style="font-size: 11px; margin-bottom: 8px">
              当前没有 impact_score ≥ {{ HIGH_IMPACT }} 的事件, 已改为显示全部事件。
            </div>
            <div v-if="filteredEvents.length" class="news-scroll">
              <div v-for="e in filteredEvents" :key="e.event_id" class="news-row">
                <div class="news-time num">
                  {{ shortTime(e.time) }}
                  <span class="src">{{ e.source || '事件' }}</span>
                </div>
                <div>
                  <div class="news-title">{{ e.title || e.text || '—' }}</div>
                  <div v-if="e.reason" class="news-sum">AI: {{ e.reason }}</div>
                  <div class="tag-line">
                    <span class="chip" :class="sentiChip(e.sentiment)">
                      {{ sentiText(e.sentiment) }}
                    </span>
                    <span v-if="e.event_type" class="chip plain">{{ e.event_type }}</span>
                    <span v-if="e.name || e.code" class="chip plain">
                      {{ e.name || '未命名' }}<span class="num news-code">{{ e.code }}</span>
                    </span>
                    <!-- 移动端这里还列「影响 xx」「AI xx」两个分数, 桌面版有意不列: 后端
                         common.py::_news_payload 里 ai_score = 情绪非中性 ? 80 : 55、
                         impact_score = (有关联个股且非中性) ? 80 : 55, 都是按情绪/关联推出来的
                         两档常数, 不是模型打的分。情绪已单独成标签, 再写"AI 80"只会让人以为
                         有一个独立的 AI 评分; 影响分只在够"高影响"门槛时作为标签出现。 -->
                    <span v-if="(e.impact_score || 0) >= HIGH_IMPACT" class="chip plain">
                      高影响 <span class="num">{{ e.impact_score }}</span>
                    </span>
                  </div>
                </div>
              </div>
            </div>
            <StateLine
              v-else
              :empty="true"
              empty-icon="🧩"
              :empty-text="
                events.length ? '当前筛选下没有事件(换一档筛选看看)' : '暂无 AI 结构化事件'
              "
            />
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
