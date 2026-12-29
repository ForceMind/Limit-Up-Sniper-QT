/**
 * 后端取数的唯一出口。
 *
 * 单一出口(本仓工程铁律1): 页面组件一律不直接 fetch —— 鉴权头、错误分级、JSON 解析
 * 这些闸门收在这里一处, 以后加(比如 401 跳登录)只改这里, 新写的页面默认被管住。
 */

/** HTTP 层失败。**判 HTTP 状态一律看状态码**(本仓铁律6), 不去猜 detail 文案。 */
export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`HTTP ${status}: ${detail}`)
    this.name = 'HttpError'
  }
}

export type QueryValue = string | number | boolean | undefined | null

function buildUrl(path: string, params?: Record<string, QueryValue>): string {
  const url = new URL(path, window.location.origin)
  for (const [k, v] of Object.entries(params ?? {})) {
    if (v === undefined || v === null || v === '') continue
    url.searchParams.set(k, String(v))
  }
  return url.pathname + url.search
}

// —— 422 参数校验失败的 detail ————————————————————————————————————
// FastAPI/pydantic 校验失败时 detail 不是字符串, 而是 [{loc, msg, type, ctx}, ...]。
// "[object Object]" 用逗号连起来; 移动端修法见 index.html api() 里 Array.isArray(d) 那段)。
// 收在这个出口修, 所有调用方一起受益。
//
// pydantic 的 msg 是英文("String should have at least 6 characters"), 而用户可见文案
// 一律中文(铁律8), 所以按 type 翻成中文。只翻用户端表单实际会撞上的几类; 其余 type
// **原样给英文 msg** —— 看得懂的英文好过被吞掉的原因, 不为了"全中文"把信息丢了。
// 约束值(几位)取 ctx 里后端给的数, 不在前端另写一份 —— 后端改了约束这里自动跟着变。

/** loc 首段是参数位置(body/query/...), 不是字段名, 显示时去掉 */
const LOC_ROOTS = new Set(['body', 'query', 'path', 'header', 'cookie'])

/** 字段名 → 中文。没列到的字段原样显示字段名(比不显示强) */
const FIELD_LABELS: Record<string, string> = {
  username: '用户名',
  password: '密码',
  captcha_id: '验证码编号',
  captcha_answer: '验证码',
  old_password: '原密码',
  new_password: '新密码',
}

type Ctx = Record<string, unknown>

const PYDANTIC_MSG: Record<string, (ctx: Ctx) => string> = {
  missing: () => '必填',
  // 空串对 min_length=1 的字段报的也是 too_short, "至少 1 位"读起来别扭, 说成"不能为空"
  string_too_short: (c) => (c.min_length === 1 ? '不能为空' : `至少 ${c.min_length} 位`),
  string_too_long: (c) => `最多 ${c.max_length} 位`,
  string_type: () => '必须是文本',
  int_parsing: () => '必须是整数',
  int_type: () => '必须是整数',
  float_parsing: () => '必须是数字',
  float_type: () => '必须是数字',
  json_invalid: () => '请求内容不是合法的 JSON',
}

function validationItemText(item: unknown): string {
  if (!item || typeof item !== 'object') return String(item)
  const it = item as { loc?: unknown; msg?: unknown; type?: unknown; ctx?: unknown }
  const loc = Array.isArray(it.loc) ? it.loc.map(String) : []
  const path = loc.length && LOC_ROOTS.has(loc[0]) ? loc.slice(1) : loc
  const field = path.map((p) => FIELD_LABELS[p] ?? p).join('.')
  const tr = typeof it.type === 'string' ? PYDANTIC_MSG[it.type] : undefined
  if (tr) {
    const ctx = it.ctx && typeof it.ctx === 'object' ? (it.ctx as Ctx) : {}
    return `${field}${tr(ctx)}` // "密码至少 6 位"
  }
  const raw = typeof it.msg === 'string' ? it.msg : JSON.stringify(item)
  return field ? `${field}: ${raw}` : raw
}

/** 把后端错误体里的 detail 变成一句给人看的话。字符串原样; 数组(422)逐条翻译; 对象取 msg。 */
export function detailText(body: unknown, status: number): string {
  const fallback = `请求失败(${status})`
  if (typeof body !== 'object' || body === null || !('detail' in body)) return fallback
  const d = (body as { detail: unknown }).detail
  if (typeof d === 'string') return d || fallback
  if (Array.isArray(d)) return d.map(validationItemText).join('；') || fallback
  if (d && typeof d === 'object') {
    const msg = (d as { msg?: unknown }).msg
    return typeof msg === 'string' && msg ? msg : JSON.stringify(d)
  }
  return d == null ? fallback : String(d)
}

/**
 * fetch 只在连不上(断网/服务没起/被拦)时抛, 浏览器给的是英文 "Failed to fetch"。
 * 翻成中文但保留原文 —— 退出失败提示要靠这句话告诉用户"为什么没退成"。
 *
 * 导出给 useDiagnose.ts 用: 诊断走的是独立 fetch(流式响应, 不能整体 res.text()
 * 解析), 但网络层失败的措辞要与本文件其余请求一致, 不重写一份。
 */
export function networkErrorText(e: unknown): string {
  return `网络请求失败, 未连上服务器(${e instanceof Error ? e.message : String(e)})`
}

/**
 * 非 2xx 响应体 → 中文错误话, 复用 detailText 的状态码/pydantic 翻译口径。
 *
 * 给 useDiagnose.ts 用: `/api/quant/diagnose` 失败时(400 代码格式错 / 401 未登录 /
 * 429 并发已满)响应体和普通接口一样是一次性 JSON, 只有成功时才是 NDJSON 流,
 * 所以判定逻辑能复用, 不用为这一个端点另写一套状态码翻译。
 */
export async function readErrorDetail(res: Response): Promise<string> {
  const text = await res.text()
  if (!text) return detailText(null, res.status)
  try {
    return detailText(JSON.parse(text), res.status)
  } catch {
    return `响应不是 JSON: ${text.slice(0, 120)}`
  }
}

async function request<T>(url: string, init: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(url, { ...init, credentials: 'same-origin' })
  } catch (e) {
    throw new Error(networkErrorText(e))
  }
  const text = await res.text()
  let body: unknown = null
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      // 拿到的不是 JSON(网关错误页/代理没起来): 原样截断报出去, 不伪装成空数据
      throw new HttpError(res.status, `响应不是 JSON: ${text.slice(0, 120)}`)
    }
  }
  if (!res.ok) throw new HttpError(res.status, detailText(body, res.status))
  return body as T
}

export async function apiGet<T>(path: string, params?: Record<string, QueryValue>): Promise<T> {
  return request<T>(buildUrl(path, params), { headers: { Accept: 'application/json' } })
}


export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(buildUrl(path), {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  })
}

/** 给界面看的一句话错误(中文, 对应铁律8"用户可见的 reason 一律中文")。 */
export function errText(e: unknown): string {
  if (e instanceof HttpError) return `${e.detail}(HTTP ${e.status})`
  if (e instanceof Error) return e.message
  return String(e)
}
