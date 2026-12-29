<script setup lang="ts">
/**
 * 登录 / 注册弹层 + 「退出未完成」提示。全应用只挂一份(AppShell 里), 开关、模式、
 * 错误都在 useAuth 的模块级状态里 —— 顶栏按钮和页面里的「登录后查看」引导块打开的是
 * 同一个弹层。外框复用 Modal.vue(Teleport / Esc / 锁滚动已在那里收口)。
 *
 * 表单**不做前端长度校验**: 用户名/密码的约束只在后端一处(auth.py::RegisterIn +
 * frontend_users.register), 前端再写一份迟早与后端对不上。违反约束时后端回 422,
 * client.ts 把它翻成中文显示在这里。
 */
import { nextTick, ref, watch } from 'vue'
import Modal from './Modal.vue'
import { useAuth } from '@/composables/useAuth'

const auth = useAuth()
const { dialog, captcha, logoutState, identityEpoch } = auth

const username = ref('')
const password = ref('')
const captchaAnswer = ref('')
const userInput = ref<HTMLInputElement | null>(null)

// 换了题, 旧答案就作废 —— 留着会让人以为答案还对得上
watch(
  () => captcha.id,
  () => {
    captchaAnswer.value = ''
  },
)

// 打开时光标落在用户名上; 关闭时清掉密码, 不让明文留在内存里的表单状态中
watch(
  () => dialog.open,
  async (open) => {
    if (!open) {
      password.value = ''
      captchaAnswer.value = ''
      return
    }
    await nextTick()
    userInput.value?.focus()
  },
)

// 身份一变(登录成功 / 退出 / 别的标签换了账号)整张表单清空, 用户名也清: 公用电脑上
watch(identityEpoch, () => {
  username.value = ''
  password.value = ''
  captchaAnswer.value = ''
})

async function submit() {
  if (dialog.busy) return
  const ok =
    dialog.mode === 'register'
      ? await auth.register(username.value, password.value, captchaAnswer.value)
      : await auth.login(username.value, password.value)
  if (ok) password.value = ''
}
</script>

<template>
  <Modal
    :open="dialog.open"
    :title="dialog.mode === 'register' ? '注册' : '登录'"
    meta="用户端账户"
    :width="380"
    @close="auth.closeAuth()"
  >
    <form class="auth-form" novalidate @submit.prevent="submit">
      <p class="auth-intro">
        登录后查看账户、持仓与策略跟随; 市场与新闻无需登录。
      </p>

      <label class="auth-field">
        <span>用户名</span>
        <input
          ref="userInput"
          v-model="username"
          class="auth-input"
          autocomplete="username"
          spellcheck="false"
        />
      </label>

      <label class="auth-field">
        <span>密码</span>
        <input
          v-model="password"
          class="auth-input"
          type="password"
          :autocomplete="dialog.mode === 'register' ? 'new-password' : 'current-password'"
        />
      </label>

      <div v-if="dialog.mode === 'register'" class="auth-field">
        <label for="auth-captcha-answer">验证码</label>
        <div class="auth-captcha">
          <span class="auth-captcha-q num" aria-live="polite">
            {{ captcha.loading ? '出题中…' : captcha.question || '—' }}
          </span>
          <input
            id="auth-captcha-answer"
            v-model="captchaAnswer"
            class="auth-input"
            inputmode="numeric"
            autocomplete="off"
            placeholder="答案"
          />
          <button
            type="button"
            class="head-btn"
            :disabled="captcha.loading"
            @click="auth.loadCaptcha()"
          >
            换一题
          </button>
        </div>
        <div v-if="captcha.error" class="auth-error">{{ captcha.error }}</div>
      </div>

      <div v-if="dialog.error" class="auth-error" role="alert">{{ dialog.error }}</div>

      <button type="submit" class="login-cta auth-submit" :disabled="dialog.busy">
        {{ dialog.busy ? '处理中…' : dialog.mode === 'register' ? '注册并登录' : '登录' }}
      </button>

      <div class="auth-switch">
        <template v-if="dialog.mode === 'login'">
          还没有账号?
          <button type="button" class="auth-link" @click="auth.setMode('register')">注册</button>
        </template>
        <template v-else>
          已有账号?
          <button type="button" class="auth-link" @click="auth.setMode('login')">登录</button>
        </template>
      </div>
    </form>
  </Modal>

  <!-- 退出失败: 服务端没确认撤销 = cookie 仍有效, 必须让人看见并能重试 -->
  <Modal
    :open="!!logoutState.error"
    title="退出未完成"
    :width="420"
    @close="auth.dismissLogoutError()"
  >
    <div class="auth-form">
      <div class="auth-error" role="alert">{{ logoutState.error }}</div>
      <p class="auth-intro">
        登录凭证是 httpOnly cookie, 页面自己删不掉; 服务端确认撤销之前, 这台电脑上的账户仍处于
        登录状态。在公用电脑上请重试到成功为止。
      </p>
      <div class="auth-actions">
        <button
          type="button"
          class="login-cta"
          :disabled="logoutState.busy"
          @click="auth.logout()"
        >
          {{ logoutState.busy ? '退出中…' : '重试退出' }}
        </button>
        <button type="button" class="head-btn" @click="auth.dismissLogoutError()">关闭</button>
      </div>
    </div>
  </Modal>
</template>
