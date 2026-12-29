/**
 * Markdown → 消毒后的 HTML。**全工程渲染 markdown 的唯一出口。**
 *
 * 为什么一定要消毒: 正文来自 `/api/quant/lhb_review`, 是自家 AI 生成的文本。
 * 移动端 index.html 头部那条注释已经写明理由 ——「内容虽为自家AI生成仍防万一」。
 * AI 输出不是可信输入: 它复述的是新闻标题、公告、营业部名称这些外部串, 提示词
 * 注入或上游数据里夹一段 `<img onerror=...>` 就会被原样写进 `v-html`。
 *
 * 与移动端的两处差异, 如实记在这里:
 *   1. 移动端从 CDN/`/static/vendor` 全局引 marked + DOMPurify, 用 `window.marked`
 *      判断"库有没有加载上", 加载失败时退回纯文本转义。本工程是真实构建, 两个库
 *      是打进 bundle 的 import —— 不存在"没加载上"这个状态, 那条退路删掉。
 *      **不保留它是有意的**: 留着就等于留下一条"消毒库没加载时照样渲染"的暗门,
 *      而那正是本仓铁律2 说的静默降级。
 *   2. 强制同步解析(`async: false`)。marked 允许配异步扩展, 那时 parse() 返回的是
 *      Promise —— 塞进 v-html 会渲染出字符串 "[object Promise]"。这里不用扩展,
 *      直接把类型钉死在 string 上, 免得将来有人加扩展时悄悄坏掉。
 */
import DOMPurify from 'dompurify'
import { marked } from 'marked'

marked.setOptions({
  async: false,
  // gfm 表格/删除线: 复盘正文里有表格(见 lhb_review 的提示词产出)
  gfm: true,
  // breaks:false —— 与移动端默认一致。AI 正文靠空行分段, 开 breaks 会把
  // 表格与列表里的软换行也变成 <br>, 排版反而更乱。
  breaks: false,
})

/**
 * 渲染一段 markdown。空串进 → 空串出(调用方据此显示空态, 不渲染一个空 div)。
 *
 * 返回值仅供 `v-html`。任何调用方都不该绕过本函数直接把外部文本塞进 v-html。
 */
export function renderMarkdown(src: string | null | undefined): string {
  const s = String(src ?? '')
  if (!s.trim()) return ''
  const raw = marked.parse(s) as string
  return DOMPurify.sanitize(raw)
}
