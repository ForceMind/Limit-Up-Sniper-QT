/**
 * 市场日期工具。
 *
 * A 股市场日按北京时间(Asia/Shanghai)算。前端多处曾用 `new Date().toISOString().slice(0,10)`
 * 取 UTC 日期 —— 北京时间 00:00–07:59 时 UTC 仍是前一天, 会把"今天"算成昨天(评审R5)。
 * 统一走本工具, 强制 Asia/Shanghai, 与用户浏览器时区无关。
 */

// en-CA locale 输出即 YYYY-MM-DD
const _fmt = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

/** 把某个时刻格式化为北京时区的 YYYY-MM-DD(默认当前时刻 = A股"今天")。 */
export function toLocalYMD(d: Date = new Date()): string {
  return _fmt.format(d)
}
