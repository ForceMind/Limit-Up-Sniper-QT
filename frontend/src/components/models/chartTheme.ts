/**
 * 图表配色: 从 CSS variables 现取, 暗/亮主题切换后重绘。
 *
 * 项目里已有的图表(EChartsCandlestick / AnalysisKChart / LimitUpLadder)都是在
 * **构建 option 的那一刻**读 `document.documentElement.classList.contains('dark')`
 * —— 主题切换时 React 不重渲染, 图就会一直留在旧配色里(切到亮色仍是暗底文字)。
 * 这里补一个 MutationObserver hook: html 的 class 变了就 setState, option 随之重算。
 */
import { useEffect, useState } from 'react'

/** 当前是否暗色 —— 随 `html.dark` 的增删实时更新。 */
export function useIsDark(): boolean {
  const [dark, setDark] = useState(
    () => typeof document !== 'undefined' && document.documentElement.classList.contains('dark'))
  useEffect(() => {
    const el = document.documentElement
    const ob = new MutationObserver(() => setDark(el.classList.contains('dark')))
    ob.observe(el, { attributes: true, attributeFilter: ['class'] })
    return () => ob.disconnect()
  }, [])
  return dark
}

export interface ChartPalette {
  accent: string; bull: string; bear: string; danger: string
  text: string; axis: string; split: string; tooltipBg: string; tooltipBorder: string
  /** 带透明度的填充色 —— 转成 zrender 认的 hsla(h, s, l, a) 逗号语法, 见 v() 注释 */
  fill: (name: 'accent' | 'bull' | 'bear' | 'danger', alpha: number) => string
}


export function chartPalette(dark: boolean): ChartPalette {
  const v = (name: string, alpha?: number) => {
    const raw = typeof document !== 'undefined'
      ? getComputedStyle(document.documentElement).getPropertyValue(name).trim()
      : ''
    if (!raw) return dark ? '#94a3b8' : '#52525B'      // 变量取不到时的兜底(不静默给透明)
    // `h s% l%` → `hsl(h, s%, l%)` / `hsla(h, s%, l%, a)`
    const parts = raw.split('/')[0].trim().split(/\s+/)
    if (parts.length < 3) {
      // 变量不是预期的三段式(理论上不会走到): 退回兜底色而不是产出 zrender 可能
      // 解析不了的字符串 —— 宁可颜色不对也不要悬停时整条线消失。
      return dark ? '#94a3b8' : '#52525B'
    }
    const [h, sat, l] = parts
    return alpha == null ? `hsl(${h}, ${sat}, ${l})` : `hsla(${h}, ${sat}, ${l}, ${alpha})`
  }
  return {
    accent: v('--accent'),
    bull: v('--bull'),
    bear: v('--bear'),
    danger: v('--danger'),
    text: v('--fg-secondary'),
    axis: v('--border'),
    split: v('--border', 0.45),
    tooltipBg: v('--surface'),
    tooltipBorder: v('--border'),
    fill: (name, alpha) => v(`--${name}`, alpha),
  }
}
