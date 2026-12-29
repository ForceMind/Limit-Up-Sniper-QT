<script setup lang="ts">
/**
 * 「登录后查看」引导块 —— 未登录时**替代**那些在公开快照里只有空壳的区块。
 *
 * 为什么不照常渲染: /api/front/public_snapshot 的 trading_account 是全 0 且
 * positions/deals 为空数组, followed_model 是 {}。照渲染出来就是"总资产 0.00"
 * "持仓 0 只""尚未跟随任何模型" —— 这几句都会被读成关于**账户真实状态**的陈述,
 * 而事实只是"你没登录, 后端没给"。用空数据冒充事实和静默回退是同一类错。
 *
 * 文案里区分三种登录态(来自 useSession, 唯一真源是 /api/front/session):
 *   · anonymous     服务端确认未登录
 *   · authenticated 会话接口说已登录, 快照却回 401 —— 两个接口互相矛盾, 如实说出来,
 *                   不假装成"未登录"(这通常是会话正好在两次请求之间过期)
 *   · unknown       会话接口自己也没答上来, 只说快照要登录, 不替服务端下结论
 *
 * 按钮打开的是顶栏同一个登录弹层(useAuth 单例)。会话接口说已登录的那种矛盾态也给按钮,
 * 文案换成"重新登录": 会话过期后重新登录正是出路, 服务端对已登录的人再次登录不拒绝。
 */
import { computed } from 'vue'
import { useAuth } from '@/composables/useAuth'
import { useSession } from '@/composables/useSession'

defineProps<{
  /** 引导块标题, 一句话说明"登录后能看到什么" */
  title: string
  /** 需要登录才能提供的具体内容, 逐项列出, 让人知道被挡住的是什么 */
  items?: string[]
}>()

const { state: authState, username } = useSession()
const { openAuth } = useAuth()

const sessionNote = computed(() => {
  switch (authState.value) {
    case 'anonymous':
      return '服务端会话接口 /api/front/session 确认: 当前未登录。'
    case 'authenticated':
      return `会话接口说当前已登录(${username.value || '未提供用户名'}), 快照接口却回 401 —— 会话可能刚过期, 重新登录或刷新页面重试。`
    default:
      return '登录状态未知(会话接口未给出答复), 这里只能确定快照接口要求登录。'
  }
})
</script>

<template>
  <div class="panel">
    <!-- 居中: 这块常与别的面板并排(概览页 grid-2), 面板等高拉伸后内容贴在顶上会
         留出一大片空白, 看着像"没加载完" -->
    <div class="panel-body" style="display: flex; align-items: center; justify-content: center">
      <div class="empty-state">
        <div class="big">🔒</div>
        {{ title }}
        <div v-if="items?.length" class="faint" style="margin-top: 8px; font-size: 11.5px">
          需要登录才能提供: {{ items.join(' · ') }}
        </div>
        <div class="faint" style="margin-top: 6px; font-size: 11px">{{ sessionNote }}</div>
        <button
          type="button"
          class="login-cta"
          style="margin-top: 14px"
          @click="openAuth('login')"
        >
          {{ authState === 'authenticated' ? '重新登录' : '登录 / 注册' }}
        </button>
      </div>
    </div>
  </div>
</template>
