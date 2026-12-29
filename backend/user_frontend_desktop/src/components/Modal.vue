<script setup lang="ts">
/**
 * 弹层 —— 全工程弹层的唯一出口(同 EChart.vue 之于图表)。
 *
 * 方案 §3.5 只把「AI复盘」「游资画像」这类**重内容**留给弹层, 席位下钻改行内展开。
 * 所以这里只做一种弹层: 居中、可滚、带标题栏。不做抽屉/侧滑/确认框的变体。
 *
 * 收在一处的四件容易漏的事:
 *   1. Teleport 到 body —— 弹层若留在 .main 里会被那层 `overflow-y:auto` 裁掉,
 *      而且 z-index 要跟面板的 box-shadow 打架。
 *   2. Esc 关闭。键盘用户没有"点遮罩"这个动作。
 *   3. 打开时锁 body 滚动, 关闭时**恢复成原来的值**而不是写死 ''——
 *      两个弹层先后打开再关闭时, 写死会把外层原本的 overflow 设置抹掉。
 *   4. 监听器在 unmount 时摘掉。弹层组件是 v-if 挂载的, 漏摘就每开一次多一个。
 */
import { onBeforeUnmount, watch } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
  /** 标题右侧的小字(日期/口径说明之类) */
  meta?: string
  /** 内容区最大宽度(px)。复盘是长文要宽, 画像是表格要更宽。 */
  width?: number
}>()

const emit = defineEmits<{ (e: 'close'): void }>()

let prevOverflow: string | null = null

function onKey(ev: KeyboardEvent) {
  if (ev.key === 'Escape') emit('close')
}

function bind() {
  if (prevOverflow !== null) return
  prevOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  window.addEventListener('keydown', onKey)
}

function unbind() {
  if (prevOverflow === null) return
  document.body.style.overflow = prevOverflow
  prevOverflow = null
  window.removeEventListener('keydown', onKey)
}

watch(
  () => props.open,
  (v) => (v ? bind() : unbind()),
  { immediate: true },
)

onBeforeUnmount(unbind)
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-mask" @click.self="emit('close')">
      <div
        class="modal-card"
        role="dialog"
        aria-modal="true"
        :style="{ maxWidth: (width || 720) + 'px' }"
      >
        <div class="modal-head">
          <h3>{{ title }}</h3>
          <span v-if="meta" class="meta">{{ meta }}</span>
          <button class="modal-close" type="button" aria-label="关闭" @click="emit('close')">
            ✕
          </button>
        </div>
        <div class="modal-body">
          <slot />
        </div>
      </div>
    </div>
  </Teleport>
</template>
