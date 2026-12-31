<script setup lang="ts">
import { onMounted, ref } from 'vue'

import GitHubRepoText from '../components/GitHubRepoText.vue'
import { fetchOidcLoginEnabled } from '../utils/oidc'
import { CAMPUS_REOPEN, needsCampusReopen } from '../utils/authSession'
import { historyOpenRecoveryCode } from '../utils/historyOpenTrace'

const oidcLoginEnabled = ref(false)
const campusReopen = needsCampusReopen()
const historyTrace = historyOpenRecoveryCode()

onMounted(async () => {
  if (!campusReopen) {
    oidcLoginEnabled.value = await fetchOidcLoginEnabled()
  }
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
    </div>
  </section>
</template>
