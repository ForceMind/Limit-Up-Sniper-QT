import { ref } from 'vue'
import { apiGet } from '@/api/client'

/**
 * 登录态。**唯一真源是服务端 `/api/front/session`**(见该端点 docstring), 不看
 * localStorage —— 本地存的 token 只能说明"这台浏览器上曾经登录过", 说明不了
 * "服务端现在还认不认这个会话"。
 *
 * 三态: unknown(还没问到) / authenticated / anonymous。**不把"没问到"塌成"未登录"**:
 * session 接口本身是公开端点(FRONT_PUBLIC_PATHS), 它要是失败, 那是网络/网关的问题,
 * 不是"你没登录", 两者不能显示成同一句话。
 *
 * 做成模块级单例(与 useSnapshot 同构): 原先这套判断是 AppShell.vue 里的组件私有状态,
 * 别的组件想知道"登录了没"只能再打一次接口。提到这里之后一次请求全应用共享。
 *
 * ⚠️ 这里的状态**不是**页面降级的判据。页面该不该渲染某块数据, 判据是取那块数据的
 * 接口自己回的状态码(见 useSnapshot 的 fromPublic): session 与 snapshot 是两个并行
 * 请求, 会话还可能正好在两次请求之间过期 —— 拿 session 的结论去决定 snapshot 的
 * 渲染, 迟早出现"session 说未登录, 于是把已经拿到的私有数据藏了"这类错。
 * 本 composable 的用途是身份展示(顶栏)与文案区分(未登录 / 会话刚过期 / 状态未知)。
 *
 * 写操作(登录/注册/退出)不在这里, 在 useAuth.ts —— 这里只负责"服务端说我是谁"。
 */
export type AuthState = 'unknown' | 'authenticated' | 'anonymous'

export interface SessionResp {
  username: string
  authenticated: boolean
}

const state = ref<AuthState>('unknown')
const username = ref('')
/** 正在问服务端。unknown 有两种: 还在问(checking) / 问了没答上来 —— 界面要分开说 */
const checking = ref(false)
let started = false
/**
 * 请求序号。跨标签同步时两个 storage 事件可能紧挨着到(另一个标签"退出再登录"=
 * 先删后写), 两次 /api/front/session 的响应顺序不保证; 晚发的请求先回、早发的后回时,
 * 没有序号就会拿旧答案覆盖新答案。
 */
let seq = 0

async function load(): Promise<void> {
  const my = ++seq
  checking.value = true
  try {
    const s = await apiGet<SessionResp>('/api/front/session')
    if (my !== seq) return
    state.value = s.authenticated ? 'authenticated' : 'anonymous'
    username.value = s.username || ''
  } catch {
    if (my !== seq) return
    // 请求失败就停在 unknown, 不冒充"未登录"
    state.value = 'unknown'
    username.value = ''
  } finally {
    if (my === seq) checking.value = false
  }
}

/**
 * 采用登录/注册/退出接口**刚刚**给出的结论(name 空串 = 已退出)。这同样是服务端的答复,
 * 不是本地猜测, 所以直接落成确定态。顺手作废还在路上的 session 请求: 它是在这次写操作
 * 之前发出的, 回来的答案已经过时。
 */
function adopt(name: string): void {
  ++seq
  checking.value = false
  state.value = name ? 'authenticated' : 'anonymous'
  username.value = name
}

export function useSession() {
  if (!started) {
    started = true
    void load()
  }
  return { state, username, checking, reload: load, adopt }
}
