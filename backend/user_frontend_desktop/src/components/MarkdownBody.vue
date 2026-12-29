<script setup lang="ts">
/**
 * 渲染一段 markdown 正文。
 *
 * 这是工程里**唯一**出现 `v-html` 的地方 —— 想渲染 markdown 就得走这个组件,
 * 消毒因此没法被绕过去(同 api/client.ts 之于取数)。内容经 lib/markdown.ts
 * 的 marked + DOMPurify, 见那里的说明。
 */
import { computed } from 'vue'
import { renderMarkdown } from '@/lib/markdown'

const props = defineProps<{ src: string | null | undefined }>()

const html = computed(() => renderMarkdown(props.src))
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- 内容已过 DOMPurify, 见 lib/markdown.ts -->
  <div class="md-body" v-html="html" />
</template>
