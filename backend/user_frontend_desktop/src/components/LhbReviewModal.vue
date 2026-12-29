<script setup lang="ts">

import type { ReviewState } from '@/composables/useLhbDrill'
import { LOGIN_REQUIRED_TEXT } from '@/composables/useLhbDrill'
import MarkdownBody from './MarkdownBody.vue'
import Modal from './Modal.vue'

const props = defineProps<{ state: ReviewState }>()
const emit = defineEmits<{ (e: 'close'): void }>()

function backendNote(): string {
  const d = props.state.data
  if (!d) return ''
  if (d.review) return ''
  return d.error || '后端未返回复盘正文'
}
</script>

<template>
  <Modal
    :open="state.open"
    title="🐉 龙虎榜深度复盘"
    :meta="state.data?.date || ''"
    :width="760"
    @close="emit('close')"
  >
    <div v-if="state.loading" class="state-line">AI 正在复盘今日龙虎榜资金博弈…</div>
    <div v-else-if="state.loginRequired" class="state-line">{{ LOGIN_REQUIRED_TEXT }}</div>
    <div v-else-if="state.error" class="state-line error">取数失败: {{ state.error }}</div>
    <template v-else-if="state.data">
      <div v-if="backendNote()" class="state-line">{{ backendNote() }}</div>
      <MarkdownBody v-else :src="state.data.review" />
      <div v-if="state.data.summary" class="review-summary">
        <div class="review-summary-title">复盘依据(后端喂给模型的当日摘要)</div>
        <div class="review-summary-body">{{ state.data.summary }}</div>
      </div>
    </template>
  </Modal>
</template>
