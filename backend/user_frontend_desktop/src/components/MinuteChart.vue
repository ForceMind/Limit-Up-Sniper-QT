<script setup lang="ts">
/**
 * 分时走势(/api/quant/stock_minute 的分钟收盘价折线 + 该标的当日买卖点标注)。
 *
 * 两个必须说清楚的口径:
 *   1. **基准线不是昨收**。A 股分时图习惯以昨收为基准线并据此染红绿, 但
 *      `/api/quant/stock_minute` 只返回当日的 t/o/h/l/c(见 market.py::
 *      quant_stock_minute), 拿不到前收盘价。这里退而用**当日首笔开盘价**做基准,
 *      并在图例里写明 —— 不拿"首笔开盘价"冒充"昨收"。
 *   2. 买卖点只标**时刻能对上分钟格**的成交(成交 time 为 HH:MM, 与行的 t 精确匹配);
 *      对不上的直接不标, 不做就近吸附 —— 标错位置比不标更误导。
 *  该接口不返回成交量, 所以没有下方的量柱(不是忘了画)。
 */
import { computed } from 'vue'
import type { ChartOption } from '@/lib/echartsSetup'
import type { MinuteMark, MinuteRow } from '@/api/types'
import { num } from '@/utils/format'
import { chartPalette, hexToRgba } from '@/utils/theme'
import EChart from './EChart.vue'

const props = withDefaults(
  defineProps<{ rows: MinuteRow[]; marks?: MinuteMark[]; height?: number }>(),
  { marks: () => [], height: 160 },
)

const closes = computed(() => props.rows.map((r) => (typeof r.c === 'number' ? r.c : null)))
/** 至少两个有效收盘价才画得出线 */
const drawable = computed(() => closes.value.filter((v) => v !== null).length >= 2)

/** 基准 = 当日首笔开盘价; 首笔没有 open 时退到首笔收盘价 */
const base = computed<number | null>(() => {
  const first = props.rows[0]
  if (!first) return null
  if (typeof first.o === 'number' && first.o > 0) return first.o
  return typeof first.c === 'number' ? first.c : null
})

const lastClose = computed<number | null>(() => {
  for (let i = closes.value.length - 1; i >= 0; i--) {
    const v = closes.value[i]
    if (v !== null) return v
  }
  return null
})

const option = computed<ChartOption | null>(() => {
  if (!drawable.value) return null
  const c = chartPalette()
  const rows = props.rows
  const b = base.value
  const lc = lastClose.value
  // 相对基准染色; 基准取不到时用中性色, 不猜方向
  const color = b === null || lc === null ? c.text2 : lc >= b ? c.bull : c.bear

  const times = new Set(rows.map((r) => r.t))
  const markData = props.marks
    .filter((m) => times.has(m.t))
    .map((m) => {
      const sell = m.side.toUpperCase().startsWith('S')
      return {
        name: sell ? '卖' : '买',
        coord: [m.t, m.price] as [string, number],
        itemStyle: { color: sell ? c.bear : c.bull },
      }
    })

  // 分钟时刻 → 当日分钟数, 用来找午休断点(11:30 的下一根是 13:01, 差 91 分钟)。
  // 不能用字符串比大小判断断点: 一个交易日内时刻是单调递增的, "11:30" < "13:01",
  // 比大小永远为假 —— 第一版就是这么写的, 午休那条刻度从来没画出来过。
  const mins = (t: string) => {
    const [h, m] = t.split(':')
    return Number(h) * 60 + Number(m)
  }

  return {
    // right 留 20: 最后一根的刻度("15:00")居中在右边界上, 留窄了会被裁成 "15:0"
    grid: { left: 2, right: 20, top: 18, bottom: 2, containLabel: true },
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
        const r = rows[arr[0]?.dataIndex ?? 0]
        if (!r) return ''
        const chg = b && typeof r.c === 'number' ? ((r.c - b) / b) * 100 : null
        const tone = chg === null ? c.text : chg >= 0 ? c.bull : c.bear
        return (
          `<div style="font-size:11px;color:${c.text2}">${r.t}</div>` +
          `<div style="font-family:${c.fontNum};font-weight:700;color:${tone}">` +
          `${num(r.c, 3)}${chg === null ? '' : `  ${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%`}</div>` +
          `<div style="font-size:10px;color:${c.text3};font-family:${c.fontNum}">` +
          `开 ${num(r.o, 3)} 高 ${num(r.h, 3)} 低 ${num(r.l, 3)}</div>`
        )
      },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: rows.map((r) => r.t),
      axisLine: { lineStyle: { color: c.border } },
      axisTick: { show: false },
      axisLabel: {
        color: c.text3,
        fontSize: 9.5,
        fontFamily: c.fontNum,
        hideOverlap: true,
        // 刻度按**时间语义**打点, 不用 echarts 按下标均分的默认值 —— 默认会落在

        // 首尾、以及午休后的第一根(时间上跳了一段的那根)。
        interval: (idx: number) =>
          idx === 0 ||
          idx === rows.length - 1 ||
          rows[idx].t.endsWith(':00') ||
          (idx > 0 && mins(rows[idx].t) - mins(rows[idx - 1].t) > 1),
      },
    },
    yAxis: {
      type: 'value',
      // 价格轴必须 scale:true —— 默认会把 0 拉进范围, 一只 12 元的票整条线会被压成直线
      scale: true,
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { lineStyle: { color: c.borderSoft } },
      axisLabel: { color: c.text3, fontSize: 9.5, fontFamily: c.fontNum },
    },
    series: [
      {
        type: 'line',
        name: '分时',
        data: closes.value,
        showSymbol: false,
        smooth: false,
        connectNulls: false, // 停牌/缺失分钟就断开, 不用直线连过去假装连续
        lineStyle: { color, width: 1.4 },
        itemStyle: { color },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: hexToRgba(color, 0.18) },
              { offset: 1, color: hexToRgba(color, 0.01) },
            ],
          },
        },
        markLine:
          b === null
            ? undefined
            : {
                silent: true,
                symbol: 'none',
                data: [{ yAxis: b }],
                lineStyle: { color: c.text3, type: 'dashed', width: 1 },
                label: {
                  show: true,
                  position: 'insideEndTop',
                  formatter: `基准 ${num(b, 3)}`,
                  fontSize: 9.5,
                  color: c.text3,
                  fontFamily: c.fontNum,
                },
              },
        markPoint: markData.length
          ? {
              symbol: 'circle',
              symbolSize: 9,
              data: markData,
              label: { show: true, position: 'top', fontSize: 9.5, color: c.text, formatter: '{b}' },
            }
          : undefined,
      },
    ],
  }
})
</script>

<template>
  <EChart v-if="option" :option="option" :height="height" />
  <div v-else class="faint" style="font-size: 11px; padding: 8px 0">
    该日分钟K不足两根, 画不出分时线
  </div>
</template>
