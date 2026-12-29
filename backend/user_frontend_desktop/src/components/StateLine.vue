<script setup lang="ts">
/**
 * 三态占位: 加载中 / 出错 / 空。
 * 三者分开显示, 不让"取数失败"长得和"今天本来就没有数据"一样(本仓铁律2 的前端版)。
 */
defineProps<{
  loading?: boolean
  error?: string
  empty?: boolean
  emptyText?: string
  emptyIcon?: string
}>()
</script>

<template>
  <div v-if="error" class="state-line error">取数失败: {{ error }}</div>
  <div v-else-if="loading" class="state-line">加载中…</div>
  <div v-else-if="empty" class="empty-state">
    <div v-if="emptyIcon" class="big">{{ emptyIcon }}</div>
    {{ emptyText || '暂无数据' }}
  </div>
</template>
