/**
 * 把 shell.css 的 CSS 变量取成 echarts 能用的具体色值。
 *
 * 为什么不在图表代码里直接写 '#dc2626': 配色真源是 src/styles/shell.css 的 :root
 * (见那份文件头部说明), 写死色号等于开第二份色板, 改配色时图表会悄悄留在旧色上。
 * 代价是要在运行时读一次 computedStyle —— 只在建图/重画时读, 不在热路径。
 */

/** 读一个 CSS 变量。取不到时返回 fallback(不返回空串, 空串会让 echarts 画成黑色)。 */
export function cssVar(name: string, fallback: string): string {
  if (typeof window === 'undefined') return fallback
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return v || fallback
}

/**
 * hex → rgba(用于渐变填充)。
 * 只认 #rgb / #rrggbb —— shell.css 里的语义色全是这两种写法。认不出的原样返回,
 * 宁可丢掉透明度也不要返回一个非法色值把整条 series 画没了。
 */
export function hexToRgba(hex: string, alpha: number): string {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return hex
  let h = m[1]
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2]
  const n = parseInt(h, 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
}

/** 图表共用的一组色(每次调用现取, 保证跟着 shell.css 走)。 */
export function chartPalette() {
  return {
    bull: cssVar('--bull', '#dc2626'),
    bear: cssVar('--bear', '#15803d'),
    accent: cssVar('--accent', '#dc1728'),
    text: cssVar('--text', '#111827'),
    text2: cssVar('--text-2', '#6b7280'),
    text3: cssVar('--text-3', '#8a94a6'),
    border: cssVar('--border', '#e5e7eb'),
    borderSoft: cssVar('--border-soft', '#edf0f4'),
    surface: cssVar('--surface', '#fff'),
    fontNum: cssVar('--font-num', 'ui-monospace, monospace'),
  }
}
