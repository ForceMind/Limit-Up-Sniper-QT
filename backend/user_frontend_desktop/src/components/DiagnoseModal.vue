<script setup lang="ts">

import { nextTick, ref } from 'vue'
import MarkdownBody from './MarkdownBody.vue'
import Modal from './Modal.vue'
import { useDiagnose } from '@/composables/useDiagnose'

const { diag, reDiagnose, closeDiagnose, fmtDiagTime } = useDiagnose()

const cooldownEl = ref<HTMLElement | null>(null)
async function onReDiagnose(): Promise<void> {
  reDiagnose()
  if (!diag.cooldownMsg) return
  await nextTick()
  cooldownEl.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}
</script>

<template>
  <Modal
    :open="diag.open"
    :title="`AI 诊断 · ${diag.name || diag.code}`"
    :meta="diag.code"
    :width="720"
    @close="closeDiagnose"
  >
    <div v-if="diag.phase === 'loading'" class="diag-loading">
      <span class="diag-spinner" />
      <div>{{ diag.loadingMsg }}</div>
      <div class="diag-progress"><div class="diag-progress-fill" :style="{ width: diag.loadingPct + '%' }" /></div>
      <div class="faint" style="margin-top: 6px; font-size: 11px">首次分析约需 20~40 秒</div>
    </div>
    <div v-else-if="diag.phase === 'error'" class="state-line error">{{ diag.error }}</div>
    <template v-else>
      <div v-if="diag.summary" class="diag-summary">{{ diag.summary }}</div>
      <MarkdownBody :src="diag.renderText" />
      <span v-if="diag.phase === 'streaming'" class="diag-cursor">▍</span>

      <div v-if="diag.phase === 'streaming'" class="diag-streaming-note">
        <span class="diag-spinner sm" />
        正在生成…已 {{ diag.content.length }} 字
      </div>

      <div v-if="diag.phase === 'done'" class="diag-footer">
        <span class="muted">
          <template v-if="diag.generatedAt">
            本报告生成于 {{ fmtDiagTime(diag.generatedAt) }}
            <span v-if="diag.cached" class="src-tag">缓存回放</span>
          </template>
        </span>
        <button type="button" class="diag-btn" @click="onReDiagnose">重新分析</button>
      </div>
      <p v-if="diag.cooldownMsg" ref="cooldownEl" class="diag-cooldown">{{ diag.cooldownMsg }}</p>
    </template>
  </Modal>
</template>
