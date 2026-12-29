<script setup lang="ts">
import { onMounted, ref } from 'vue'

import GitHubRepoText from '../components/GitHubRepoText.vue'
import { fetchOidcLoginEnabled } from '../utils/oidc'
import { CAMPUS_REOPEN, takeCampusReopen } from '../utils/authSession'

const oidcLoginEnabled = ref(false)
const campusReopen = ref(takeCampusReopen())

onMounted(async () => {
  oidcLoginEnabled.value = await fetchOidcLoginEnabled()
})

function loginWithSso() {
  window.location.href = `${import.meta.env.BASE_URL}api/auth/oidc/login`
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
          返回学校中控，在「学校智能体」中重新打开 StudyAgent。若中控无法登录，请联系学校账号管理员核对账号。
        </p>
        <p v-else>请使用学校统一账号登录，登录后可继续使用答疑、知识库与管理功能。</p>
      </div>
      <button
        v-if="oidcLoginEnabled"
        class="login-submit"
        :class="campusReopen ? 'secondary-button' : 'primary-button'"
        type="button"
        @click="loginWithSso"
      >
        {{ campusReopen ? '使用统一平台账号登录' : '使用统一平台登录' }}
      </button>
      <p v-else-if="!campusReopen" class="login-note">统一平台登录暂未启用，请联系管理员。</p>
    </div>
  </section>
</template>
