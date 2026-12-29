<script setup lang="ts">
/**
 * 资金曲线(累计已实现盈亏折线)。
 *
 * 数据由调用方用 utils/equity.ts::equityPoints 算好传进来 —— 那份算法是移动端
 * equityPoints 的逐条复刻, 这里只负责画, 不碰口径。
 *
 * 画法上有意与移动端手绘 SVG 不同的两处(方案 §3.3 要的就是这两点):
 *   - hover 出 tooltip 看某一笔成交后的累计值(手绘 SVG 做不到);
 *   - 零轴参考线常驻, 一眼看出何时由亏转盈。
 * 涨跌配色跟随 shell.css 的 --bull/--bear: 最新累计为正用红, 为负用绿。
 */
import { computed } from 'vue'
import type { ChartOption } from '@/lib/echartsSetup'
import type { EquityPoint } from '@/utils/equity'
import { signedMoney } from '@/utils/format'
import { chartPalette, hexToRgba } from '@/utils/theme'
import EChart from './EChart.vue'

const props = withDefaults(defineProps<{ points: EquityPoint[]; height?: number }>(), {
  height: 220,
})

/** 只有"起点"一个点时画不出线 —— 让调用方显示空态, 不画一条假的水平线。 */
const drawable = computed(() => props.points.length >= 2)

const option = computed<ChartOption | null>(() => {
  if (!drawable.value) return null
  const c = chartPalette()
  const pts = props.points
  const last = pts[pts.length - 1].value
  const color = last >= 0 ? c.bull : c.bear

  // y 轴刻度单位**全轴统一**: 只要最大绝对值上了万, 每一格都用"万", 不出现

  const maxAbs = Math.max(...pts.map((p) => Math.abs(p.value)))
  const inWan = maxAbs >= 1e4
  /** 全部成交都还没产生已实现盈亏(只买未卖 / 冲正记录被剔完)时, 整条线压在 0 上 */
  const flat = maxAbs === 0
  // 0 单独写成 "0": "0.0万" 读起来像个很小的非零数, 而零轴恰恰是这张图最该看清的一格。
  // 平线时只留 0 那一格的刻度: 强制 -1~1 之后, ±1 这两格在"盈亏"语境下没有意义。
  const axisFmt = (v: number) => {
    if (v === 0) return '0'
    if (flat) return ''
    return inWan ? (v / 1e4).toFixed(1) + '万' : String(Math.round(v))
  }

  return {
    // right 留 30: 最后一个 x 标签(形如 "09-10 14:30")居中在最右一格上, 留窄了

    grid: { left: 4, right: 30, top: 16, bottom: 4, containLabel: true },
    tooltip: {
      trigger: 'axis',
      // confine: 把提示框关在图容器内。持仓页右栏只有 360px 宽, 不关会溢出到

      confine: true,
      axisPointer: { type: 'line', lineStyle: { color: c.text3, type: 'dashed' } },
      backgroundColor: c.surface,
      borderColor: c.border,
      borderWidth: 1,
      textStyle: { color: c.text, fontSize: 11 },
      formatter: (params: unknown) => {
        const arr = (Array.isArray(params) ? params : [params]) as Array<{ dataIndex?: number }>
        const i = arr[0]?.dataIndex ?? 0
        const p = pts[i]
        if (!p) return ''
        const v = signedMoney(p.value)
        const tone = p.value >= 0 ? color : c.bear
        return (
          `<div style="font-size:11px;color:${c.text2}">${p.label}</div>` +
          `<div style="font-family:${c.fontNum};font-weight:700;color:${tone}">${v}</div>` +
          `<div style="font-size:10px;color:${c.text3}">累计已实现盈亏</div>`
        )
      },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: pts.map((p) => p.label),
      axisLine: { lineStyle: { color: c.border } },
      axisTick: { show: false },
      axisLabel: { color: c.text3, fontSize: 10, fontFamily: c.fontNum, hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      // scale 保持默认 false: 0 必须在坐标范围内, 否则零轴参考线会跑到画布外,
      // 和移动端 min(0,...)/max(0,...) 的取值范围一致。
      //
      // minInterval:1 —— 盈亏是以元计的量, 刻度不该出现小数。不加的话金额很小时
      // echarts 会切出 0/0.2/0.4/… 这种刻度, 经整数格式化后变成 "0 0 0 1 1 1"

      minInterval: flat ? undefined : 1,
      // 平线时数据范围是 [0,0], 没有范围可切 —— 固定成 -1~1, 让 0 停在正中间。
      min: flat ? -1 : undefined,
      max: flat ? 1 : undefined,
      interval: flat ? 1 : undefined,
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { lineStyle: { color: c.borderSoft } },
      axisLabel: { color: c.text3, fontSize: 10, fontFamily: c.fontNum, formatter: axisFmt },
    },
    series: [
      {
        type: 'line',
        name: '累计已实现盈亏',
        data: pts.map((p) => p.value),
        // 点少时显示节点(每个节点=一笔成交, 有信息量); 点多了会糊成一片
        showSymbol: pts.length <= 40,
        symbolSize: 4,
        smooth: false,
        lineStyle: { color, width: 1.8 },
        itemStyle: { color },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: hexToRgba(color, 0.22) },
              { offset: 1, color: hexToRgba(color, 0.02) },
            ],
          },
        },
        markLine: {
          silent: true,
          symbol: 'none',
          data: [{ yAxis: 0 }],
          lineStyle: { color: c.text3, type: 'dashed', width: 1 },
          label: { show: false },
        },
      },
    ],
  }
})
</script>

<template>
  <EChart v-if="option" :option="option" :height="height" />
</template>
