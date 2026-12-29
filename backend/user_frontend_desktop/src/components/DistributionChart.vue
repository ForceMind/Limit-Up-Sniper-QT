<script setup lang="ts">
/**
 * 涨跌分布 —— 真正的横向柱状图(方案 §3.5「涨跌分布(换成真横向柱状图)」)。
 *
 * 取代阶段0 用的 CSS 条形(.dist-track/.dist-fill)。换 echarts 拿到的不是"更好看",
 * 是 CSS 条形做不到的三件事: hover 读出该桶的只数与占比、坐标轴保证各条长度可比、
 * 数值标签跟着条走不用另开一列对齐。
 *
 * 两个口径决定:
 *   1. **纵轴顺序照后端给的顺序从上往下排**(`<-5%` 在最上、`>5%` 在最下)。echarts
 *      category 轴默认把 data[0] 放在**底部**, 所以要 inverse:true 掰回来 —— 不掰
 *      的话整张图相对阶段0 的列表上下颠倒, 看惯了的人会读反。
 *   2. 条长用 count(只数)而不是 pct。后端两个都给, 但 pct 是 count 的派生量,
 *      画 count 时 hover 里再补 pct 即可; 反过来画 pct 就把"今天一共多少只票"
 *      这个量级信息丢了。
 */
import { computed } from 'vue'
import type { ChartOption } from '@/lib/echartsSetup'
import { chartPalette } from '@/utils/theme'
import EChart from './EChart.vue'

const props = withDefaults(
  defineProps<{
    buckets: Array<{ label: string; count: number; pct: number }>
    height?: number
  }>(),
  { height: 214 },
)

/**
 * 涨跌方向: 标签里带 `-` 或"跌"的算下跌(绿), 其余算上涨(红)。
 * 判据沿用阶段0 那个函数, 没有改 —— 后端桶标签是 `<-5%`/`-5~-3%`/`0~1%`/`>5%`
 * 这种写法, 负号是唯一稳定可判的方向信号(`-1~0%` 也确实是下跌桶)。
 */
function isDown(label: string): boolean {
  return label.includes('-') || label.includes('跌')
}

const option = computed<ChartOption | null>(() => {
  const b = props.buckets
  if (!b.length) return null
  const c = chartPalette()
  const total = b.reduce((s, x) => s + (x.count || 0), 0)

  return {
    // 右侧留 46: 每条末端有一个数值标签, 留窄了最长的那条(数千只)会被裁掉。
    grid: { left: 2, right: 46, top: 6, bottom: 2, containLabel: true },
    tooltip: {
      trigger: 'item',
      confine: true,
      backgroundColor: c.surface,
      borderColor: c.border,
      borderWidth: 1,
      textStyle: { color: c.text, fontSize: 11 },
      formatter: (params: unknown) => {
        const p = params as { dataIndex?: number }
        const row = b[p.dataIndex ?? -1]
        if (!row) return ''
        // 占比用后端给的 pct(它和 count 出自同一次聚合); 后端没给时才现算,
        // 现算的那份标出来源不同 —— 不把两种来源混成一个看不出区别的数字。
        const share =
          typeof row.pct === 'number' && Number.isFinite(row.pct)
            ? row.pct.toFixed(2) + '%'
            : total > 0
              ? ((row.count / total) * 100).toFixed(2) + '%(前端现算)'
              : '—'
        const color = isDown(row.label) ? c.bear : c.bull
        return (
          `<div style="font-size:11px;color:${c.text2}">涨跌幅 ${row.label}</div>` +
          `<div style="font-family:${c.fontNum};font-weight:700;color:${color}">${row.count} 只</div>` +
          `<div style="font-size:10px;color:${c.text3}">占全市场 ${share}</div>`
        )
      },
    },
    xAxis: {
      type: 'value',
      // 轴标签与网格线全关: 每根条末端已经写着只数, 再放一条 0/500/1000 的刻度
      // 只是重复信息, 还要吃掉面板本就不宽的高度。
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { show: false },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'category',
      inverse: true, // 见文件头口径决定 1
      data: b.map((x) => x.label),
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { show: false },
      axisLabel: { color: c.text2, fontSize: 11, fontFamily: c.fontNum },
    },
    series: [
      {
        type: 'bar',
        name: '只数',
        data: b.map((x) => ({
          value: x.count || 0,
          itemStyle: { color: isDown(x.label) ? c.bear : c.bull },
        })),
        barMaxWidth: 15,
        itemStyle: { borderRadius: [0, 3, 3, 0] },
        label: {
          show: true,
          position: 'right',
          color: c.text2,
          fontSize: 11,
          fontFamily: c.fontNum,
        },
      },
    ],
  }
})
</script>

<template>
  <EChart v-if="option" :option="option" :height="height" />
</template>
