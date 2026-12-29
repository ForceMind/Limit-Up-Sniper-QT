import { computed, ref } from 'vue'

/**
 * 顶栏「日期回看」的模块级单例状态(与 useAuth/useSession/useSnapshot 同构 ——
 * 顶栏的日期选择器与 useSnapshot/useNews 三处必须读同一个"当前选中的日期",
 * 不能各自维护一份互相不同步的状态)。
 *
 * 空串 = 最新(不传 as_of)。这不是新发明的值: 后端 validate_snapshot_as_of
 * 本来就把空串当"今天", useSnapshot/useNews 现有的"不传等于最新"语义原样沿用,
 * 不为"今天"另造一个字符串。
 *
 * ⚠️ 这个文件只管"选中了哪天"这一份状态本身, **不管选中后要不要刷新页面**——
 * 那是 useSnapshot/useAuth 的事(见下面 setAsOf 的说明), 这里不依赖它们, 避免
 * useSnapshot → useDate → useAuth → useSnapshot 这种模块间循环 import。
 */
const asOf = ref('')

/**
 * 日期选择器的上限(Asia/Shanghai, 与移动端 index.html::localToday() 同一算法/
 * 同一时区)。不用浏览器本地时区或 `new Date().toISOString()`: A股服务端与移动端
 * 判"今天"固定按 Asia/Shanghai, 用户机器时区若在西半球, `toISOString()` 会把
 * "今天"算成"明天", 选择器上限就会比服务端认的今天多一天。
 *
 * 只在模块加载时算一次(与 mobile 的 this.asOf = this.localToday() 同一取舍):
 * 页面长时间开着跨了午夜, 这个值会晚一天更新 —— 无害(后端 validate_snapshot_as_of
 * 仍是权威校验, 选到"过期上限"只会被 400 拒绝, 不会读到错数据), 不为这个低概率场景
 * 引入定时器。
 */
function shanghaiToday(): string {
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date())
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? ''
  return `${get('year')}-${get('month')}-${get('day')}`
}

const maxDate = shanghaiToday()

/**
 * 日期选择器的下限, 与后端 snapshot.py::SNAPSHOT_AS_OF_MAX_AGE_DAYS(730 天)对齐 ——
 * 数值本身没法跨语言共享, 这里写死一份并在注释里点名源头, 后端改了这个值前端需要
 * 同步改(与 StrategyView.vue::REBALANCE_AT、NewsView.vue::HIGH_IMPACT 同一惯例:
 * 后端口径改了前端跟着改, 不是运行时同步)。只是选择器的 UX 提示, 真正的边界校验
 * 权威仍在后端 —— 前端这里选超了也只会等 400 回来, 不会读到假数据。
 */
const MAX_AGE_DAYS = 730
// 纯日历日减法按 UTC 午夜算: 若以 +08:00 午夜起算, 那一刻在 UTC 是前一天 16:00,
// toISOString() 取的是 UTC 日期, 会比上海日期早一天 —— 选择器放行的最早一天恰好被
const minDate = (() => {
  const d = new Date(`${maxDate}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() - MAX_AGE_DAYS)
  return d.toISOString().slice(0, 10)
})()

/** 当前是否处于历史日期视图(选了非空且非今天的日期) —— 判据与后端 is_history_view 对齐 */
const isHistoryView = computed(() => !!asOf.value && asOf.value !== maxDate)

/**
 * 切换日期。只改这一份状态, 返回值是"是否真的变了"(同值点两次/选中同一天不重复触发)。
 *
 * 不在这里顺带触发刷新: 调用方(AppShell.vue 的日期输入框)在状态真的变了之后,
 * 自己去调 useAuth().accountStateChanged() —— 那个函数已经是"账户之外的东西变了,
 * 需要整页重建"的通用出口(策略页模型换绑同样这么用, 见 ModelLeaderboard.vue),
 * 这里不重复实现一套"清空重拉 + RouterView 换 key"的逻辑, 也不为了少一行调用
 * 代码而引入模块间循环依赖。
 */
function setAsOf(v: string): boolean {
  const next = v || ''
  if (next === asOf.value) return false
  asOf.value = next
  return true
}

function backToLatest(): boolean {
  return setAsOf('')
}

export function useDateLookback() {
  return { asOf, maxDate, minDate, isHistoryView, setAsOf, backToLatest }
}
