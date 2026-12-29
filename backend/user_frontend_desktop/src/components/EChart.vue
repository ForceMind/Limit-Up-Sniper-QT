<script setup lang="ts">
/**
 * echarts 容器 —— 全工程画图的唯一出口(本仓铁律1 的前端版: init/resize/dispose
 * 这些容易漏的收尾收在一处, 新加的图默认被管住)。
 *
 * 三件必须做对的事:
 *   1. 实例用 shallowRef 存。echarts 实例是带大量内部循环引用的对象, 被 Vue 深度
 *      响应式代理后会出现难查的渲染异常, 官方也要求 markRaw/shallowRef。
 *   2. resize 用 ResizeObserver 盯容器, 不是监听 window.resize —— 桌面版是
 *      grid 布局, 左侧导航/面板宽度变化时 window 尺寸根本没变, 只监听 window
 *      会留下一张宽度错误的图。
 *   3. option 变化用 notMerge —— 合并模式下"上一只标的的买卖点标注"会残留在
 *      新标的的图上(markPoint/markLine 尤其明显)。
 */
import { onBeforeUnmount, onMounted, shallowRef, watch } from 'vue'
import { echarts, type ChartOption, type EChartsInstance } from '@/lib/echartsSetup'

const props = withDefaults(
  defineProps<{
    option: ChartOption | null
    /** 图高(px)。宽度由容器撑满。 */
    height?: number
  }>(),
  { height: 180 },
)

const el = shallowRef<HTMLDivElement | null>(null)
const chart = shallowRef<EChartsInstance | null>(null)
let ro: ResizeObserver | null = null

function render() {
  if (!chart.value || !props.option) return
  chart.value.setOption(props.option, { notMerge: true })
}

onMounted(() => {
  if (!el.value) return
  chart.value = echarts.init(el.value, undefined, { renderer: 'canvas' })
  render()
  ro = new ResizeObserver(() => chart.value?.resize())
  ro.observe(el.value)
})

watch(() => props.option, render)

onBeforeUnmount(() => {
  ro?.disconnect()
  ro = null
  chart.value?.dispose()
  chart.value = null
})
</script>

<template>
  <div ref="el" class="echart" :style="{ height: height + 'px' }" />
</template>
