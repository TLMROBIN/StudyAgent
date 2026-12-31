<script setup lang="ts">
import { onMounted, ref } from 'vue'

import GitHubRepoText from '../components/GitHubRepoText.vue'
import { fetchOidcLoginEnabled } from '../utils/oidc'
import { shouldShowLocalLogin, shouldShowOidcLogin, type OidcLoginConfig } from '../utils/oidcConfig'
import { CAMPUS_REOPEN, needsCampusReopen, newGeneration, storeAuthTokens } from '../utils/authSession'
import { historyOpenRecoveryCode } from '../utils/historyOpenTrace'
import { api } from '../utils/api'

const oidcLoginEnabled = ref(false)
const localLoginEnabled = ref(false)
const localUsername = ref('')
const localPassword = ref('')
const localLoginError = ref('')
const localLoginBusy = ref(false)
const campusReopen = needsCampusReopen()
const historyTrace = historyOpenRecoveryCode()

onMounted(async () => {
  let config: OidcLoginConfig | null = null
  try {
    const { data } = await api.get<OidcLoginConfig>('/auth/oidc/config', { skipAuthRedirect: true })
    config = data
  } catch {
    config = null
  }
  if (!campusReopen) {
    oidcLoginEnabled.value = await fetchOidcLoginEnabled()
  }
  localLoginEnabled.value = shouldShowLocalLogin(config)
})

function loginWithSso() {
  window.location.href = `${import.meta.env.BASE_URL}api/auth/oidc/login`
}

async function loginWithLocalPassword() {
  if (localLoginBusy.value) return
  localLoginError.value = ''
  localLoginBusy.value = true
  try {
    const { data } = await api.post('/auth/local/login', {
      username: localUsername.value.trim(),
      password: localPassword.value,
    }, { skipAuthRedirect: true })
    storeAuthTokens(data.access_token, data.refresh_token)
    // 记录一次新会话代：其他标签页的旧会话据此失效（与 OIDC 登录语义一致）
    newGeneration('login')
    // 必须整页跳转：auth store 在页面加载时初始化，客户端路由跳转不会重读 localStorage
    window.location.href = `${import.meta.env.BASE_URL}${data.role === 'student' ? 'student' : 'admin'}`
  } catch (error) {
    localLoginError.value = extractLoginError(error)
  } finally {
    localLoginBusy.value = false
  }
}

function extractLoginError(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : '登录失败，请稍后重试'
}
</script>

<template>
  <section class="login-page">
    <div class="login-hero">
      <a class="toolbox-link" href="http://10.50.159.62/platform/" aria-label="于博的工具箱，返回功能选择目录页">于博的工具箱</a>
      <p class="eyebrow">LAN Classroom AI</p>
      <h1>让答疑更像一场耐心的推理训练</h1>
      <p>
        StudyAgent 结合校本知识库与多轮引导，陪你从已知条件出发，一步步形成自己的解题思路。
      </p>
      <ul class="feature-list">
        <li>支持多轮追问与类似练习，可按知识点、年级和难度匹配题目。</li>
        <li>面向平板设备设计，支持校内局域网部署。</li>
      </ul>
      <div class="login-hero-meta">
        <p class="login-note login-note--hero">目前仅具备物理知识库与题库，其他学科等待完善中</p>
        <GitHubRepoText tone="dark" />
      </div>
    </div>
    <div class="login-card">
      <div class="login-card-head">
        <p class="eyebrow">Secure Access</p>
        <h2>{{ campusReopen ? CAMPUS_REOPEN : '统一认证登录' }}</h2>
        <p v-if="campusReopen" role="status">
          从学校智能体广场进入的同学，只能回到广场重新打开 StudyAgent。
        </p>
        <p v-else>从学校智能体广场进入的同学，只能回到广场重新打开 StudyAgent。直接访问本页的同学可使用学校统一账号登录。</p>
      </div>
      <p v-if="historyTrace" class="login-note">诊断编号 {{ historyTrace }}</p>
      <button
        v-if="!campusReopen && oidcLoginEnabled"
        class="primary-button login-submit"
        type="button"
        @click="loginWithSso"
      >
        使用统一平台登录
      </button>
      <p v-else-if="!campusReopen" class="login-note">统一平台登录暂未启用，请联系管理员。</p>
      <form
        v-if="localLoginEnabled"
        class="local-login"
        @submit.prevent="loginWithLocalPassword"
      >
        <p class="local-login-title">临时登录（本机测试）</p>
        <input
          v-model="localUsername"
          class="local-login-input"
          type="text"
          name="username"
          autocomplete="username"
          placeholder="用户名（admin / student）"
          required
        >
        <input
          v-model="localPassword"
          class="local-login-input"
          type="password"
          name="password"
          autocomplete="current-password"
          placeholder="密码"
          required
        >
        <p v-if="localLoginError" class="local-login-error">{{ localLoginError }}</p>
        <button
          class="primary-button login-submit"
          type="submit"
          :disabled="localLoginBusy"
        >
          {{ localLoginBusy ? '登录中…' : '临时登录' }}
        </button>
      </form>
>>>>>>> main
    </div>
  </section>
</template>

<style scoped>
.local-login {
  margin-top: 1.25rem;
  padding-top: 1rem;
  border-top: 2px solid rgba(24, 33, 47, 0.12);
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
}

.local-login-title {
  margin: 0;
  font-size: 0.85rem;
  opacity: 0.75;
}

.local-login-input {
  width: 100%;
  padding: 0.55rem 0.75rem;
  border: 1px solid rgba(24, 33, 47, 0.16);
  border-radius: 10px;
  background: #f5f6f7;
  color: var(--ink, #20242b);
  font: inherit;
  box-sizing: border-box;
  transition: border-color 150ms var(--ease-out-quart, ease), background 150ms var(--ease-out-quart, ease);
}

.local-login-input:focus {
  outline: none;
  border-color: var(--ink, #20242b);
  background: #ffffff;
}

.local-login-error {
  margin: 0;
  font-size: 0.85rem;
  color: #e5484d;
}
</style>
