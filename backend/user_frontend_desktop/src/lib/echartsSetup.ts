/**
 * ECharts 按需注册 —— 模式抄自管理端 frontend/src/lib/echartsSetup.ts, 实现独立。
 *
 * 只注册本工程**实际用到**的图表与组件: 全量 `import * as echarts from 'echarts'`
 * 会带进 ~1MB 的 chunk, 而桌面版目前只画两种图(资金曲线折线 / 分时折线)。
 * 漏注册的后果是运行时空图而不是编译报错 —— 新增图表类型必须在这里补 use()。
 *
 * 依赖清单(逐个对应真实用法, 不预留"将来可能用到"的):
 *   LineChart              资金曲线 + 分时走势
 *   BarChart               涨跌分布横向柱状图(阶段2, 方案 §3.5)
 *   GridComponent          三张图都要坐标系
 *   TooltipComponent       hover 看某点数值(方案 §3.3 明确要求)
 *   AxisPointerComponent   tooltip trigger:'axis' 的十字准星
 *   MarkLineComponent      资金曲线零轴参考线 / 分时图基准线
 *   MarkPointComponent     分时图上的买卖点标注
 *   CanvasRenderer         不用 SVG renderer(分时 240 点 + 频繁 resize, canvas 更稳)
 */
import { BarChart, type BarSeriesOption } from 'echarts/charts'
import { LineChart, type LineSeriesOption } from 'echarts/charts'
import {
  AxisPointerComponent,
  GridComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
  type AxisPointerComponentOption,
  type GridComponentOption,
  type MarkLineComponentOption,
  type MarkPointComponentOption,
  type TooltipComponentOption,
} from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  LineChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  AxisPointerComponent,
  MarkLineComponent,
  MarkPointComponent,
  CanvasRenderer,
])

/**
 * 本工程允许出现的 option 形状。用 ComposeOption 而不是全量 `EChartsOption`:
 * 全量类型会让"用了没注册的组件"在编译期照样通过, 直到运行时才发现图是空的。
 */
export type ChartOption = echarts.ComposeOption<
  | LineSeriesOption
  | BarSeriesOption
  | GridComponentOption
  | TooltipComponentOption
  | AxisPointerComponentOption
  | MarkLineComponentOption
  | MarkPointComponentOption
>

/** echarts/core 的实例类型与全量 'echarts' 的不兼容, 全工程统一用这个标注。 */
export type EChartsInstance = ReturnType<typeof echarts.init>

export { echarts }
