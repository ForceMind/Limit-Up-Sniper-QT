<script setup lang="ts">
/** 交割类列表的翻页条(成交历史 / 已清仓共用), 只有一页时不渲染 */
defineProps<{ page: number; pages: number }>()
defineEmits<{ prev: []; next: [] }>()
</script>

<template>
  <div v-if="pages > 1" class="pager">
    <button type="button" class="head-btn" :disabled="page <= 1" @click="$emit('prev')">上一页</button>
    <span class="meta">{{ page }} / {{ pages }}</span>
    <button type="button" class="head-btn" :disabled="page >= pages" @click="$emit('next')">下一页</button>
  </div>
</template>
