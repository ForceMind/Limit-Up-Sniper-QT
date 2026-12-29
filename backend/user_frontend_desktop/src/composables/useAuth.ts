import { reactive, ref, watch } from 'vue'
import { apiGet, apiPost, errText } from '@/api/client'
import type { AuthOkResp, CaptchaResp } from '@/api/types'
import { useSession } from './useSession'
import { resetSnapshotForIdentityChange } from './useSnapshot'

/**
 * 登录 / 注册 / 退出 + 跨标签身份同步。口径逐条对照移动端 backend/user_frontend/index.html
 * (loginFrontend / registerFrontend / logout / _syncIdentity / _watchIdentityAcrossTabs)。
 *
 * 为什么单独一个文件而不是塞进 useSession: useSession 只回答"服务端说我是谁"(只读、
 * 三态), 顶栏、引导块、将来任何页面都读它; 这里是**会改变身份**的写操作, 外加弹层的
 * 开关与表单错误这类 UI 状态。混在一起, 只想读登录态的组件也要背上弹层状态。
 *
 * 模块级单例: 顶栏按钮和页面里的「登录后查看」引导块打开的必须是**同一个**弹层。
 *
 * —— 身份变化之后的刷新 ——————————————————————————————————————
 * 登录/注册/退出成功, 或别的标签换了账号, 统一走 identityChanged():
 *   ① 快照先清空再重拉(见 useSnapshot::resetSnapshotForIdentityChange 为什么要清空);
 *   ② identityEpoch +1, AppShell 拿它当 <RouterView> 的 key, **当前页整页重建**。
 * ② 这样做而不是让每个页面自己 watch 登录态: 页面里还有各自的私有取数与缓存
 * (策略页的 model_actions、新闻页的来源标记、市场页龙虎榜席位缓存 —— 后者需要登录,
 * 退出后若留着就是把登录才能看的数据留给了游客)。逐页 watch 是 opt-in, 新写的页面
 * 什么都不做就会漏; 重建是 opt-out, 新页面默认就对(本仓铁律1)。代价是身份变化那一刻
 * 当前页的本地 UI 状态(展开行/筛选)复位, 身份变化是低频事件, 可以接受。
 */

export type AuthMode = 'login' | 'register'

/**
 * 跨标签广播用的 key —— **与移动端同名**。桌面版与移动端同源、共用同一份 localStorage,
 * 同一浏览器里一个移动端标签换了账号, 桌面标签也要知道。值只是个"有变化"的信号, 收到后
 * 一律回服务端问, 不信广播里的值。
 */
const IDENTITY_KEY = 'qt_front_username'

const dialog = reactive({
  open: false,
  mode: 'login' as AuthMode,
  busy: false,
  /** 登录/注册失败原因(中文, 来自后端 detail); 空串 = 没出错 */
  error: '',
})

const captcha = reactive({
  id: '',
  question: '',
  loading: false,
  /** 单独一个错误位: 注册失败后换题, 换题本身若失败(比如 429), 不能把注册的失败原因盖掉 */
  error: '',
})

const logoutState = reactive({
  busy: false,
  /** 非空 = 最近一次退出**没有**被服务端确认, 用户仍处于登录状态 */
  error: '',
})

/** 身份代数, 每次身份变化 +1(用法见文件头) */
const identityEpoch = ref(0)

const session = useSession()
let captchaSeq = 0
let installed = false

function identityChanged(): void {
  identityEpoch.value++
  void resetSnapshotForIdentityChange()
}

function signedIn(name: string): void {
  session.adopt(name)
  dialog.open = false
  dialog.error = ''
  identityChanged()
}

/** 服务端有了新答复 → 同步广播位。只在确定态上写, unknown(没问到)不动它。 */
function mirrorIdentity(): void {
  const st = session.state.value
  if (st === 'unknown') return
  const want = st === 'authenticated' ? session.username.value : ''
  try {
    const have = localStorage.getItem(IDENTITY_KEY) ?? ''
    if (have === want) return // 值没变就不写: 写了同值也不触发事件, 省得来回问
    if (want) localStorage.setItem(IDENTITY_KEY, want)
    else localStorage.removeItem(IDENTITY_KEY)
  } catch (e) {
    // 隐私模式等场景 localStorage 可能不可用: 本标签照常工作, 只是别的标签收不到
    // 这次变化 —— 如实记一笔, 不假装广播成功
    console.warn('[useAuth] localStorage 不可用, 其它标签收不到这次身份变化:', e)
  }
}

/**
 * 回服务端重新问一次"我是谁"; 身份变了(或问不出来)就走 identityChanged()。
 * 问不出来(unknown)也刷新: 快照接口会按浏览器里实际带着的 cookie 回状态码,
 * 页面据此降级或恢复, 不继续显示上一个身份的数据。
 */
async function recheck(): Promise<void> {
  const before = `${session.state.value}:${session.username.value}`
  await session.reload()
  const after = `${session.state.value}:${session.username.value}`
  if (after !== before || session.state.value === 'unknown') identityChanged()
}

function install(): void {
  if (installed) return
  installed = true
  // 全应用生命周期只装一次, 不摘: 桌面版只有一个根组件, 不存在"卸载后监听器泄漏"
  watch([session.state, session.username], mirrorIdentity, { immediate: true })
  // storage 事件只在**别的**同源标签改了 localStorage 时触发(改动的标签自己收不到)。
  // key === null 是别的标签调了 localStorage.clear(), 广播位也跟着没了, 同样要问。
  window.addEventListener('storage', (ev) => {
    if (ev.key !== IDENTITY_KEY && ev.key !== null) return
    void recheck()
  })
}

function openAuth(mode: AuthMode = 'login'): void {
  dialog.mode = mode
  dialog.error = ''
  dialog.open = true
  if (mode === 'register') void loadCaptcha()
}

function setMode(mode: AuthMode): void {
  if (dialog.mode === mode) return
  dialog.mode = mode
  dialog.error = ''
  if (mode === 'register') void loadCaptcha()
}

function closeAuth(): void {
  dialog.open = false
  dialog.error = ''
}

async function loadCaptcha(): Promise<void> {
  const my = ++captchaSeq
  captcha.loading = true
  captcha.error = ''
  captcha.id = ''
  captcha.question = ''
  try {
    const c = await apiGet<CaptchaResp>('/api/auth/captcha')
    if (my !== captchaSeq) return
    captcha.id = c.captcha_id || ''
    captcha.question = c.question || ''
  } catch (e) {
    if (my !== captchaSeq) return
    captcha.error = `验证码获取失败: ${errText(e)}`
  } finally {
    if (my === captchaSeq) captcha.loading = false
  }
}

async function adoptOrAsk(r: AuthOkResp): Promise<void> {
  if (r.username) {
    signedIn(r.username)
    return
  }
  // 后端契约是一定回 username; 真没回就不拿输入框里的字冒充, 回服务端问
  dialog.open = false
  await recheck()
}

async function login(username: string, password: string): Promise<boolean> {
  if (dialog.busy) return false
  dialog.busy = true
  dialog.error = ''
  try {
    // scope 必须是 frontend: 不传会走管理端登录(auth.py::login)
    const r = await apiPost<AuthOkResp>('/api/auth/login', {
      scope: 'frontend',
      username,
      password,
    })
    await adoptOrAsk(r)
    return true
  } catch (e) {
    dialog.error = errText(e)
    return false
  } finally {
    dialog.busy = false
  }
}

async function register(username: string, password: string, answer: string): Promise<boolean> {
  if (dialog.busy) return false
  dialog.busy = true
  dialog.error = ''
  try {
    const r = await apiPost<AuthOkResp>('/api/auth/register', {
      username,
      password,
      captcha_id: captcha.id,
      captcha_answer: answer,
    })
    await adoptOrAsk(r)
    return true
  } catch (e) {
    dialog.error = errText(e)
    // 验证码一次性(服务端校验即销毁): 失败**不管什么原因**都换新题 —— 前端分不清
    // 这次失败时题有没有被消耗(429/网络中断/校验在题之前还是之后), 一律换最稳
    void loadCaptcha()
    return false
  } finally {
    dialog.busy = false
  }
}

/**
 * 退出。**只有服务端确认撤销才算退出**(移动端 logout() 注释是完整理由):
 * 凭证是 httpOnly cookie, 页面自己删不掉 —— 服务端没撤销时界面若显示"游客",
 * cookie 仍然有效, 公用电脑上就是把账户留给下一个人。所以失败重试一次, 仍失败就保留
 * 已登录状态, 如实说"退出未完成"。
 */
async function logout(): Promise<void> {
  if (logoutState.busy) return
  logoutState.busy = true
  // 不先清 error: 失败弹层重试期间保持打开, 否则会闪一下
  let ok = false
  let lastErr: unknown = null
  for (let attempt = 0; attempt < 2 && !ok; attempt++) {
    try {
      // scope=frontend: 只撤用户端会话。不传时服务端连管理端会话一起注销
      // (同一浏览器里两个域都登着时, 点这里会把后台也踢下线)
      await apiPost('/api/auth/logout', { scope: 'frontend' })
      ok = true
    } catch (e) {
      lastErr = e
    }
  }
  logoutState.busy = false
  if (!ok) {
    logoutState.error = `退出未完成: ${errText(lastErr)}。你仍处于登录状态, 请稍后重试。`
    return // 不动任何本地状态: 界面必须与真实会话一致
  }
  logoutState.error = ''
  session.adopt('')
  identityChanged()
}

function dismissLogoutError(): void {
  logoutState.error = ''
}

export function useAuth() {
  install()
  return {
    dialog,
    captcha,
    logoutState,
    identityEpoch,
    openAuth,
    setMode,
    closeAuth,
    loadCaptcha,
    login,
    register,
    logout,
    dismissLogoutError,
    recheck,
    /**
     * 账户状态变了但用户身份没变。两处用例:
     *   ① 策略跟随页换绑/首次跟随模型 —— 账户从零重建, 持仓/曲线全变了
     *      (见 ModelLeaderboard.vue)。
     *   ② 顶栏日期回看切换日期 —— 快照/新闻要按新的 as_of 重取(见 AppShell.vue,
     *      composables/useDate.ts)。
     * 与登录/注册/退出内部用的是**同一个** identityChanged(): 快照清空重拉 + RouterView
     * 用 identityEpoch 当 key 整页重建, 不为"账户之外的东西变了导致要整页刷新"这类场景
     * 各写一套刷新逻辑(见文件头 —— 逐页 watch 是 opt-in 新写的地方会漏, 重建是 opt-out)。
     */
    accountStateChanged: identityChanged,
  }
}
