<script setup lang="ts">
/**
 * 游资席位画像弹层(方案 §3.5)。
 *
 * 列与移动端 index.html 同名弹层一致(游资/营业部 · 上榜 · 净买入 · 胜率 · 次日溢价),
 * 桌面版多两列: **买入额** 与 **样本数**。加样本数的理由是移动端那张表的真问题 ——
 * 胜率 100% 在 1 个样本上和在 40 个样本上长得一模一样, 而这两件事不是一回事;
 * 后端本来就返回了 `samples`, 不显示等于把它藏了。
 *
 * 金额单位: 后端给的 `buy_amount_yi`/`net_yi` **已经是亿**(build_profiles 里除过 1e8),
 * 这里只补单位字, 不再换算 —— 再除一次就是移动端那类静默口径错。
 */
import type { ProfilesState } from '@/composables/useLhbDrill'
import { LOGIN_REQUIRED_TEXT } from '@/composables/useLhbDrill'
import { DASH, int, num, pct, tone } from '@/utils/format'
import Modal from './Modal.vue'

const props = defineProps<{ state: ProfilesState }>()
const emit = defineEmits<{ (e: 'close'): void }>()

/** 亿为单位的金额。取不到就「—」, 不显示 "0亿"。 */
function yi(v: number | null | undefined): string {
  return typeof v === 'number' && Number.isFinite(v) ? num(v) + '亿' : DASH
}

/** 胜率/次日溢价样本为 0 时后端给 null —— 显示「—」而不是 0%, 两者含义完全不同。 */
function winRate(v: number | null): string {
  return v == null ? DASH : num(v, 1) + '%'
}

/** 后端 200 但没有画像时给的是 note(席位缓存还没积累), 不是错误。 */
function emptyNote(): string {
  const d = props.state.data
  return d?.note || d?.error || '暂无席位画像(龙虎榜拉取席位后逐日积累)'
}
</script>

<template>
  <Modal
    :open="state.open"
    title="🎯 游资席位画像"
    :meta="state.data?.total_depts ? `共 ${state.data.total_depts} 个席位 · 按上榜次数排序` : '按上榜次数排序'"
    :width="860"
    @close="emit('close')"
  >
    <div v-if="state.loading" class="state-line">加载游资画像…</div>
    <div v-else-if="state.loginRequired" class="state-line">{{ LOGIN_REQUIRED_TEXT }}</div>
    <div v-else-if="state.error" class="state-line error">取数失败: {{ state.error }}</div>
    <div v-else-if="!state.data?.profiles.length" class="state-line">{{ emptyNote() }}</div>
    <table v-else class="data-table seat-table">
      <thead>
        <tr>
          <th>游资 / 营业部</th>
          <th>上榜</th>
          <th>个股</th>
          <th>买入额</th>
          <th>净买入</th>
          <th>胜率</th>
          <th>次日溢价</th>
          <th>样本</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(p, i) in state.data.profiles.slice(0, 60)" :key="p.dept || i">
          <!-- 识别出游资时表格只显示游资代号(与移动端一致), 营业部原名收进 title,
               不让它彻底消失 —— 同一个游资可能挂在多个营业部下。 -->
          <td :title="p.tag ? `${p.tag} · ${p.dept}` : p.dept">
            <span v-if="p.tag" class="seat-dept tagged"><span class="seat-flag">🎯</span>{{ p.tag }}</span>
            <span v-else>{{ p.dept }}</span>
          </td>
          <td class="num">{{ int(p.appearances) }}</td>
          <td class="num">{{ int(p.stocks) }}</td>
          <td class="num">{{ yi(p.buy_amount_yi) }}</td>
          <td class="num" :class="tone(p.net_yi)">{{ yi(p.net_yi) }}</td>
          <td class="num">{{ winRate(p.win_rate) }}</td>
          <td class="num" :class="tone(p.avg_next_ret)">
            {{ p.avg_next_ret == null ? DASH : pct(p.avg_next_ret) }}
          </td>
          <td class="num faint">{{ int(p.samples) }}</td>
        </tr>
      </tbody>
    </table>
  </Modal>
</template>
