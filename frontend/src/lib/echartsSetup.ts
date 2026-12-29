// ECharts 按需注册(梳理P3): 原 5 处 `import * as echarts from 'echarts'` 全量引入
// (~1.06MB chunk)。改 echarts/core + 只注册项目实际用到的图表/组件, chunk 约减半,
// 移动端(主战场)首屏更快。新增图表类型/组件时在此 use() 补注册(漏注册=运行时空图)。
//
// 已核实全 8 个图表文件用量:
//   series: candlestick / bar / line
//   组件:  grid / tooltip / dataZoom / markLine / markPoint / markArea / graphic /
//          title / legend / axisPointer
//   renderer: canvas
import { BarChart, CandlestickChart, GraphChart, HeatmapChart, LineChart, TreeChart } from 'echarts/charts'
import {
  AxisPointerComponent,
  DataZoomComponent,
  GraphicComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TitleComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  CandlestickChart, BarChart, LineChart, TreeChart, HeatmapChart, GraphChart,   // Tree/Heatmap/Graph: 决策透视
  GridComponent, TooltipComponent, DataZoomComponent,
  MarkLineComponent, MarkPointComponent, MarkAreaComponent,
  GraphicComponent, TitleComponent, LegendComponent, AxisPointerComponent,
  VisualMapComponent,   // heatmap 必需
  CanvasRenderer,
])

// 实例类型: echarts/core 的 init 返回 EChartsType, 与全量 'echarts' 的 ECharts 类型标识
// 不同(私有 _ssr 属性), 直接混用会报不兼容。全项目统一用此类型标注 chart 实例。
export type EChartsInstance = ReturnType<typeof echarts.init>

export { echarts }
export default echarts
