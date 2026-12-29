<script setup lang="ts">
/**
 * 「部分数据取数失败」说明条 —— snapshot.degraded_blocks 里本页关心的块(blocks)有失败时
 * 显示, 列出块名与原因。与 HistoryNoticeBanner 同一位置、同一套 .stub-banner 骨架, 换成
 * 报错配色(同 .state-line.error): 这些位置显示的「—」是"取不到", 不是"没有"。
 */
import { computed } from 'vue'
import type { FrontSnapshot } from '@/api/types'
import { DEGRADED_BLOCK_LABELS, degradedAmong } from '@/utils/degraded'

const props = defineProps<{
  snap?: Pick<FrontSnapshot, 'degraded_blocks'> | null
  blocks: readonly string[]
}>()

const items = computed(() => degradedAmong(props.snap, props.blocks))
</script>

<template>
  <div v-if="items.length" class="stub-banner error">
    <b>部分数据取数失败</b>
    <span>
      <template v-for="(d, i) in items" :key="d.block">
        {{ i ? ' · ' : '' }}{{ DEGRADED_BLOCK_LABELS[d.block] ?? d.block }}({{ d.reason }})
      </template>
      —— 这些位置显示的「—」是暂时取不到, 不是没有数据; 稍后刷新重试。
    </span>
  </div>
</template>
