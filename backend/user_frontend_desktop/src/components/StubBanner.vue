<script setup lang="ts">

import { computed } from 'vue'
import { useSnapshot } from '@/composables/useSnapshot'
import type { StubMark } from '@/api/types'

const props = defineProps<{ mark?: StubMark | null }>()
const { data: snap } = useSnapshot()

const info = computed<StubMark | null>(() => props.mark ?? snap.value?._stub ?? null)
</script>

<template>
  <div v-if="info" class="stub-banner">
    <b>开发桩数据</b>
    <span>{{ info.note }}</span>
    <span class="src-tag">{{ info.origin }}</span>
  </div>
</template>
