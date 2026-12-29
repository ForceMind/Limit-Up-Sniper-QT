<script setup lang="ts">

defineProps<{ name: string }>()
</script>

<template>
  <svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
    <template v-if="name === 'overview'">
      <rect x="3" y="3" width="7" height="9" rx="1.5" />
      <rect x="14" y="3" width="7" height="5" rx="1.5" />
      <rect x="14" y="12" width="7" height="9" rx="1.5" />
      <rect x="3" y="16" width="7" height="5" rx="1.5" />
    </template>
    <template v-else-if="name === 'positions'">
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 3.5 V12 L17 14.5" />
    </template>
    <template v-else-if="name === 'strategy'">
      <rect x="5" y="5" width="14" height="14" rx="2" />
      <path d="M9 1v4M15 1v4M9 19v4M15 19v4" />
    </template>
    <template v-else-if="name === 'market'">
      <path d="M3 20 V9 M9 20 V4 M15 20 V12 M21 20 V7" />
    </template>
    <template v-else-if="name === 'news'">
      <rect x="3.5" y="4" width="17" height="16" rx="1.5" />
      <path d="M7 9h10M7 13h10M7 17h6" />
    </template>
  </svg>
</template>
