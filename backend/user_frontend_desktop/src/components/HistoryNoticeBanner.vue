<script setup lang="ts">
/**
 * 「已切到历史日期」说明条 —— 选了历史日期时 snapshot.history_notice.message 原样显示,
 * 告诉用户这个日期下哪些块其实还是当前值(具体哪几块由各页面自己按
 * utils/historyNotice.ts::isCurrentScopeBlock 在对应面板上标注, 这条横幅只放整页级说明)。
 *
 * 与 PublicSnapshotNote.vue 同一视觉(复用 .stub-banner), 触发条件不同: 那个看
 * fromPublic(有没有登录), 这个看 history_notice 是否非空(有没有选历史日期) ——
 * 两者可以同时出现(未登录 + 选了历史日期), 所以是两个独立组件, 不合并成一个。
 */
import { computed } from 'vue'
import type { HistoryNotice } from '@/api/types'

const props = defineProps<{ notice?: HistoryNotice | null }>()

const visible = computed(() => !!props.notice?.message)
</script>

<template>
  <div v-if="visible" class="stub-banner">
    <b>历史日期{{ notice?.as_of ? ' · ' + notice.as_of : '' }}</b>
    <span>{{ notice?.message }}</span>
  </div>
</template>
