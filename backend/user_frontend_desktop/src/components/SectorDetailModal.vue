<script setup lang="ts">
/**
 * 板块下钻弹层: 行业/概念涨幅榜点行 → 该板块成分股今日涨跌(对等旧 PC 端
 * backend/user_frontend/index.html 的 sectorDetail 弹层)。
 *
 * 只做展示, 状态与取数在 MarketView.vue(入口只有市场页一处, 不需要做成跨页单例)。
 *
 * 四种结果分开显示, 不互相冒充:
 *   - HTTP 层失败(断网/5xx) → 取数失败
 *   - 后端 200 但 available=false → 原样显示后端给的 hint(如"板块表未同步")。
 *     这是一个明确的后端状态, 不是"没数据", 所以不套空态的图标和文案。
 *   - available=true 但没有成分股 → 空态
 *   - 有列表 → 列表; 后端只回涨幅前 limit 只, 全部只数(count)更多时在标题栏说明
 *
 * 点行 = AI 个股诊断。先关掉本弹层再打开诊断: 两个弹层都走 Modal.vue(同一个
 * z-index), 叠放次序由 Teleport 挂到 body 的先后决定; 本弹层随市场页挂载, 晚于
 * AppShell 里的诊断/登录弹层, 不关的话诊断会开在本弹层**下面**, 点了像没反应。
 */
import { computed, nextTick } from 'vue'
import type { SectorDetailState } from '@/api/types'
import { useDiagnose } from '@/composables/useDiagnose'
import { num, pct, tone } from '@/utils/format'
import Modal from './Modal.vue'
import StateLine from './StateLine.vue'

const props = defineProps<{ state: SectorDetailState }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const { openDiagnose } = useDiagnose()

const title = computed(
  () => `${props.state.kind === 'concept' ? '💡' : '🏭'} ${props.state.sector}`,
)

/** 只数说明只在列表真的显示出来时给 —— 加载中/出错/不可用时没有可信的 count。 */
const meta = computed(() => {
  const s = props.state
  const parts = [s.kind === 'concept' ? '概念板块' : '行业板块']
  if (!s.loading && !s.error && s.available && s.stocks.length) {
    if (s.count != null && s.count > s.stocks.length) {
      parts.push(`共 ${s.count} 只, 显示涨幅前 ${s.stocks.length} 只`)
    } else if (s.count != null) {
      parts.push(`共 ${s.count} 只`)
    }
    parts.push('点行看 AI 诊断')
  }
  return parts.join(' · ')
})

/**
 * 先关本弹层, 等一个 tick 再开诊断(未登录时是登录框)。不能同一轮里一关一开:
 * 两个 Modal.vue 的 watch 同批执行, 先后按组件创建顺序 —— 若诊断那个先绑定
 * (记下的"原值"是本弹层设的 hidden)、本弹层后解绑, 诊断关掉时会把 body.overflow
 * 恢复成 hidden, 所有弹层都关了页面仍被锁着。
 */
async function pick(symbol: string, name: string): Promise<void> {
  emit('close')
  await nextTick()
  openDiagnose(symbol, name)
}
</script>

<template>
  <Modal :open="state.open" :title="title" :meta="meta" :width="600" @close="emit('close')">
    <StateLine v-if="state.loading || state.error" :loading="state.loading" :error="state.error" />

    <div v-else-if="!state.available" class="state-line">{{ state.hint }}</div>
    <StateLine v-else-if="!state.stocks.length" :empty="true" empty-text="该板块暂无成分股" />
    <table v-else class="data-table">
      <thead>
        <tr>
          <th>#</th>
          <th class="txt">名称</th>
          <th>收盘</th>
          <th>涨跌幅</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="(s, i) in state.stocks"
          :key="s.symbol"
          tabindex="0"
          @click="pick(s.symbol, s.name)"
          @keydown.enter.prevent="pick(s.symbol, s.name)"
          @keydown.space.prevent="pick(s.symbol, s.name)"
        >
          <td class="num faint">{{ i + 1 }}</td>
          <td class="txt">
            <span class="pos-name">{{ s.name || s.symbol }}</span>
            <span class="pos-code num">{{ s.symbol }}</span>
          </td>
          <td class="num">{{ num(s.close) }}</td>
          <td class="num" :class="tone(s.chg)">{{ pct(s.chg) }}</td>
        </tr>
      </tbody>
    </table>
  </Modal>
</template>
