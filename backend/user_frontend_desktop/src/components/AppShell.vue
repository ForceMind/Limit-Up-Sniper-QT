<script setup lang="ts">

import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '@/composables/useAuth'
import { useDateLookback } from '@/composables/useDate'
import { useSession } from '@/composables/useSession'
import { useSnapshot } from '@/composables/useSnapshot'
import { NAV_ITEMS } from '@/router'
import AuthDialog from './AuthDialog.vue'
import DiagnoseModal from './DiagnoseModal.vue'
import NavIcon from './NavIcon.vue'

const route = useRoute()
const { data: snap, loading: snapLoading } = useSnapshot()

const pageTitle = computed(
  () => NAV_ITEMS.find((i) => i.name === route.name)?.title ?? '概览',
)

/**
 * 导航高亮自己算, 不用 RouterLink 的 active-class: 那个规则下 `/` 是所有路径的
 * 祖先, "概览"会在每一页都亮着。这里 `/` 只在精确匹配时亮, 其余按前缀匹配
 * (将来加 /positions/xxx 子路由也能对)。
 */
function isActive(path: string): boolean {
  return path === '/' ? route.path === '/' : route.path.startsWith(path)
}

// —— 登录态: 判断逻辑与三态语义原样搬进 composables/useSession.ts(模块级单例),
//    这里只消费。搬家的原因是未登录引导块也要用同一份登录态, 而它原本是本组件的
//    私有 ref —— 两处各打一次 /api/front/session 迟早出现两处结论不一致。
const { state: authState, username, checking } = useSession()

//    "登陆/注册"/"退出", 桌面版替换它就要对等提供。身份(用户名/未登录)从左边的
//    session-pill 挪到右侧入口旁显示, 不在顶栏上出现两次。
const auth = useAuth()
const { identityEpoch, logoutState } = auth

//    没交付)。状态在 composables/useDate.ts(模块级单例, useSnapshot/useNews 都读它);
//    这里只管 UI 与"选了新日期之后要不要刷新"的编排 —— 复用 accountStateChanged
//    (整页重建 + 快照清空重拉), 不为日期变化另写一套刷新逻辑(见 useDate.ts 里
//    setAsOf 为什么不把这一步内置进去的说明)。
const dateLookback = useDateLookback()
// 解构成顶层绑定, 不在模板里用 dateLookback.xxx 取: <script setup> 模板的 ref 自动解包
// 只对**顶层** setup 绑定生效, 嵌套在普通对象属性里的 ref 取到的是 ref 对象本身
const { asOf, maxDate, minDate, isHistoryView } = dateLookback
function onDateInput(e: Event): void {
  const v = (e.target as HTMLInputElement).value
  if (dateLookback.setAsOf(v)) auth.accountStateChanged()
}
function onBackToLatest(): void {
  if (dateLookback.backToLatest()) auth.accountStateChanged()
}

const sessionText = computed(() => {
  if (snapLoading.value && !snap.value) return '数据加载中'
  const parts: string[] = []
  const sched = snap.value?.jobs?.scheduler
  if (sched) parts.push(sched.market_open ? '交易中' : '休市')
  const asOf = snap.value?.market_breadth?.as_of || snap.value?.as_of
  if (asOf) parts.push(`数据截至 ${asOf}`)
  return parts.length ? parts.join(' · ') : '行情状态未知'
})

const marketOpen = computed(() => snap.value?.jobs?.scheduler?.market_open === true)
const modelName = computed(() => snap.value?.followed_model?.name ?? '')

// 顶栏时钟(参考文件里是 #clock)
const clock = ref('--:--:--')
let timer: number | undefined
function tick() {
  clock.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
}
onMounted(() => {
  tick()
  timer = window.setInterval(tick, 1000)
})
onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
})
</script>

<template>
  <div class="shell">
    <div class="topbar">
      <div class="brand">
        <span class="mark"><span class="dot" /></span>
        涨停狙击手
        <span class="sub">桌面版 · {{ pageTitle }}</span>
      </div>
      <div class="divider" />
      <div class="session-pill" :class="{ open: marketOpen }">
        <span class="led" />{{ sessionText }}
      </div>
      <div class="date-picker" :class="{ active: isHistoryView }">
        <input
          type="date"
          class="date-input"
          :min="minDate"
          :max="maxDate"
          :value="asOf"
          title="按日期回看历史快照: 新闻与推荐信号按该日呈现, 账户/大盘/策略等其余板块仍显示当前值"
          @change="onDateInput"
        />
        <button
          v-if="isHistoryView"
          type="button"
          class="topbar-btn"
          title="回到最新数据(清空已选日期)"
          @click="onBackToLatest"
        >
          回到最新
        </button>
      </div>
      <div class="topbar-right">
        <span class="refresh-note">{{ clock }}</span>
        <span v-if="modelName" class="refresh-note" style="color: var(--shell-text)">
          跟随 {{ modelName }}
        </span>
        <div class="divider" />
        <!-- 三态分开: 已登录 / 还在问服务端(不闪登录按钮) / 未登录或问不出来。
             问不出来(unknown)时仍给登录按钮 —— 登录对任何当前状态都是安全的动作 -->
        <template v-if="authState === 'authenticated'">
          <span class="topbar-user" :title="`当前登录: ${username}`">{{ username || '已登录' }}</span>
          <button
            type="button"
            class="topbar-btn"
            :disabled="logoutState.busy"
            @click="auth.logout()"
          >
            {{ logoutState.busy ? '退出中…' : '退出' }}
          </button>
        </template>
        <span v-else-if="checking" class="refresh-note">登录状态获取中</span>
        <template v-else>
          <button
            v-if="authState === 'unknown'"
            type="button"
            class="topbar-btn"
            title="会话接口 /api/front/session 没有答复, 点此重新询问服务端"
            @click="auth.recheck()"
          >
            登录状态未知 · 重试
          </button>
          <button type="button" class="login-cta" @click="auth.openAuth('login')">
            登录 / 注册
          </button>
        </template>
      </div>
    </div>

    <nav class="nav">
      <RouterLink
        v-for="item in NAV_ITEMS"
        :key="item.name"
        :to="item.path"
        :title="item.title"
        :class="['nav-item', { active: isActive(item.path) }]"
        active-class="rl-active"
        exact-active-class="rl-exact"
      >
        <NavIcon :name="item.name" />
        <span class="lb">{{ item.label }}</span>
      </RouterLink>
    </nav>

    <main class="main">
      <!-- key = 身份代数: 登录/退出/别的标签换账号时当前页整页重建, 页面私有的取数与
           缓存(操作记录、龙虎榜席位等)随之作废重取。理由见 composables/useAuth.ts 文件头 -->
      <RouterView :key="identityEpoch" />
    </main>

    <AuthDialog />
    <DiagnoseModal />
  </div>
</template>
