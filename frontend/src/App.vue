<script setup lang="ts">
import { computed, provide, ref, watch, watchEffect } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import QuickGuideModal from './components/QuickGuideModal.vue'
import UserNoticeModal from './components/UserNoticeModal.vue'
import { useAuthStore } from './stores/auth'
import { fetchFeedbackUnreadSummary, fetchIncentiveSummary, type FeedbackUnreadSummary } from './utils/api'
import { forceLoginRedirect } from './utils/navigation'
import { OPEN_QUICK_GUIDE_KEY, type QuickGuideTab } from './utils/quickGuide'

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'studyagent-sidebar-collapsed'

/** 折叠态导航图标：16×16 线性图标，与 nav-link__icon 配合使用 */
const NAV_ICONS: Record<string, string> = {
  chat: 'M2.5 3.5h11v7h-6l-3 3v-3h-2z',
  growth: 'M2.5 13.5v-4M6.5 13.5V7M10.5 13.5V9M14.5 13.5V4.5M2 7.5l4-3 3 2 4.5-3.5',
  feedback: 'M2.5 3h11v7.5h-5L5 13.5v-3H2.5zM5.5 6.5h5M5.5 8.5h3',
  board: 'M2.5 2.5h11v11h-11zM2.5 6h11M6 6v7.5',
  book: 'M3 2.5h4.5a2 2 0 0 1 2 2v9a2 2 0 0 0-2-1.5H3zM14.5 2.5H10a2 2 0 0 0-2 2v9a2 2 0 0 1 2-1.5h4.5z',
  archive: 'M2 4h12v3H2zM3.5 7v6h9V7M6.5 9.5h3',
  shield: 'M8 2 3 4v4c0 3 2 5 5 6 3-1 5-3 5-6V4zM5.8 7.8l1.6 1.6 3-3.2',
  agent: 'M8 2.5v2M5 6.5h6a1.5 1.5 0 0 1 1.5 1.5v4A1.5 1.5 0 0 1 11 13.5H5a1.5 1.5 0 0 1-1.5-1.5V8A1.5 1.5 0 0 1 5 6.5zM6 9.5h.01M10 9.5h.01M8 2.5a1 1 0 1 1 .01 2',
  roles: 'M8 2a2.2 2.2 0 1 1 0 4.4A2.2 2.2 0 0 1 8 2zM3.5 13.5c0-2.5 2-4.5 4.5-4.5s4.5 2 4.5 4.5M12.5 6.5a1.8 1.8 0 1 0 .01-3.6M13.5 10c1 .5 1.5 1.6 1.5 3.5',
  model: 'M3 4.5h10v7H3zM5.5 7h1M9.5 7h1M6 9.5c1.2 1 2.8 1 4 0',
  config: 'M8 5.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5zM8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M12.6 3.4l-1.4 1.4M4.8 11.2l-1.4 1.4',
  users: 'M6 3.5a2.2 2.2 0 1 1 0 4.4A2.2 2.2 0 0 1 6 3.5zM1.8 13c0-2.3 1.9-4.2 4.2-4.2s4.2 1.9 4.2 4.2M10.8 4a1.8 1.8 0 1 1 .01 3.6M11.5 8.8c1.6.4 2.7 1.9 2.7 4.2',
  guide: 'M3 2.5h10v11H3zM5.5 5.5h5M5.5 8h5M5.5 10.5h3',
}

interface NavigationItem {
  to: string
  label: string
  icon: string
  showUnreadDot?: boolean
}

function readSidebarCollapsed() {
  if (typeof window === 'undefined') {
    return false
  }
  const saved = window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)
  return saved === null ? window.location.pathname.includes('/student') : saved === '1'
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const sidebarCollapsed = ref(readSidebarCollapsed())
const unreadSummary = ref<FeedbackUnreadSummary>({
  unread_feedback_replies: 0,
  unread_release_notes: 0,
  has_unread: false,
})
const hasUnreadPraise = ref(false)

const requiresAuth = computed(() => route.matched.some((record) => record.meta.requiresAuth))
const showShell = computed(() => route.path !== '/login')
const shellActive = computed(() => showShell.value && !!auth.user)
const chatActive = computed(() => route.meta.chat === true)
const sidebarIsCollapsed = computed(() => sidebarCollapsed.value)
const quickGuideOpen = ref(false)
const routeReady = computed(() => !requiresAuth.value || auth.initialized)
const userNoticeVisible = computed(() => shellActive.value && Boolean(auth.user?.must_accept_user_notice))
const userNoticeVersion = computed(() => auth.user?.current_user_notice_version || '2026-11-v1')
const quickGuideTab = ref<QuickGuideTab>('all')
const quickGuideVisible = computed(() => shellActive.value && quickGuideOpen.value && !userNoticeVisible.value)

function openQuickGuide(tab: QuickGuideTab = 'all') {
  quickGuideTab.value = tab
  quickGuideOpen.value = true
}

provide(OPEN_QUICK_GUIDE_KEY, openQuickGuide)

watch(shellActive, (active) => {
  if (!active) {
    quickGuideOpen.value = false
  }
})
const navigationItems = computed<NavigationItem[]>(() => {
  const items: NavigationItem[] = []

  const role = auth.user?.role
  if (role === 'student' || role === 'teacher') {
    items.push(role === 'student'
      ? { to: '/student', label: '学生答疑', icon: 'chat' }
      : { to: '/teacher/chat', label: '答疑会话', icon: 'chat' })
    items.push({
      to: `/${role}/growth`,
      label: '我的成长',
      icon: 'growth',
      showUnreadDot: hasUnreadPraise.value,
    })
    items.push({
      to: `/${role}/feedback`,
      label: '意见反馈',
      icon: 'feedback',
      showUnreadDot: unreadSummary.value.has_unread,
    })
  }

  if (auth.user?.role !== 'student') {
    items.push(
      { to: '/admin', label: '统计看板', icon: 'board' },
      { to: '/admin/knowledge', label: '知识库', icon: 'book' },
    )
  }

  if (auth.user?.role === 'admin') {
    items.push(
      { to: '/admin/feedback', label: '意见反馈', icon: 'feedback' },
      { to: '/admin/conversations', label: '会话归档', icon: 'archive' },
      { to: '/admin/audit', label: '审计日志', icon: 'shield' },
      { to: '/admin/agent', label: '智能体配置', icon: 'agent' },
      { to: '/admin/roles', label: '教学角色', icon: 'roles' },
      { to: '/admin/models', label: '模型管理', icon: 'model' },
      { to: '/admin/system-config', label: '系统参数', icon: 'config' },
      { to: '/admin/users', label: '用户管理', icon: 'users' },
    )
  }

  return items
})
const sidebarUserBadge = computed(() => {
  const name = auth.user?.full_name?.trim() || ''
  if (!name) {
    return '用户'
  }
  return name.slice(Math.max(0, name.length - 2))
})

watchEffect(() => {
  if (auth.initialized && requiresAuth.value && !auth.user && route.path !== '/login') {
    forceLoginRedirect()
  }
})

watch(() => auth.user?.role, (role) => {
  if (window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY) === null) {
    sidebarCollapsed.value = role === 'student'
  }
})

watch(
  () => [auth.initialized, auth.user?.id, auth.user?.role, route.fullPath] as const,
  ([initialized, , role], _, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    if (!initialized || (role !== 'student' && role !== 'teacher')) {
      unreadSummary.value = {
        unread_feedback_replies: 0,
        unread_release_notes: 0,
        has_unread: false,
      }
      hasUnreadPraise.value = false
      return
    }
    fetchFeedbackUnreadSummary()
      .then((summary) => {
        if (active) unreadSummary.value = summary
      })
      .catch(() => {
        if (!active) return
        unreadSummary.value = {
          unread_feedback_replies: 0,
          unread_release_notes: 0,
          has_unread: false,
        }
      })
    fetchIncentiveSummary()
      .then((summary) => {
        if (active) hasUnreadPraise.value = summary.has_unread_praise
      })
      .catch(() => {
        if (active) hasUnreadPraise.value = false
      })
  },
  { immediate: true },
)

async function handleLogout() {
  if (!window.confirm('确定退出登录吗？')) {
    return
  }
  const redirectedToSso = await auth.logout()
  if (!redirectedToSso) {
    router.push('/login')
  }
}

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, sidebarCollapsed.value ? '1' : '0')
}

async function handleDeclineUserNotice() {
  const redirectedToSso = await auth.logout()
  if (!redirectedToSso) {
    router.push('/login')
  }
}
</script>

<template>
  <div
    :class="[
      'app-root',
      {
        'app-root--shell': shellActive,
        'app-root--plain': !shellActive,
        'app-root--sidebar-collapsed': shellActive && sidebarIsCollapsed,
        'app-root--student-chat': shellActive && chatActive,
      },
    ]"
  >
    <div class="ambient ambient-one"></div>
    <div class="ambient ambient-two"></div>
    <aside v-if="shellActive" :class="['app-sidebar', { 'app-sidebar--collapsed': sidebarIsCollapsed }]">
      <div class="sidebar-body">
        <div class="sidebar-head">
          <button class="sidebar-toggle" type="button" :aria-expanded="!sidebarIsCollapsed" aria-label="展开或收起侧边栏" @click="toggleSidebar">
            <svg class="sidebar-toggle__icon" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M10.5 3 5.5 8l5 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
        <nav class="nav-list">
          <RouterLink
            v-for="item in navigationItems"
            :key="item.to"
            :to="item.to"
            :title="item.label"
            :aria-label="item.label"
          >
            <svg class="nav-link__icon" viewBox="0 0 16 16" aria-hidden="true">
              <path :d="NAV_ICONS[item.icon] || NAV_ICONS.chat" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <span class="nav-link__label">{{ item.label }}</span>
            <span v-if="item.showUnreadDot" class="nav-unread-dot" aria-label="有未读内容"></span>
          </RouterLink>
          <button
            type="button"
            title="使用指南"
            aria-label="使用指南"
            aria-haspopup="dialog"
            :aria-expanded="quickGuideVisible"
            @click="openQuickGuide()"
          >
            <svg class="nav-link__icon" viewBox="0 0 16 16" aria-hidden="true">
              <path :d="NAV_ICONS.guide" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <span class="nav-link__label">使用指南</span>
          </button>

        </nav>
      </div>
      <div class="sidebar-footer">
        <div class="profile-chip">
          <div class="profile-chip__info">
            <strong>{{ sidebarIsCollapsed ? sidebarUserBadge : auth.user.full_name }}</strong>
            <span v-if="!sidebarIsCollapsed">{{ auth.user.role }}</span>
          </div>
          <button type="button" class="sidebar-logout" aria-label="退出登录" title="退出登录" @click="handleLogout">
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="M6.5 2.5h-2a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h2M10 5l3 3-3 3M13 8H6.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </aside>
    <main
      :class="[
        'app-main',
        {
          'app-main--plain': !shellActive,
          'app-main--student-chat': shellActive && chatActive,
        },
      ]"
    >
      <div v-if="!routeReady" class="auth-guard">
        <p class="panel-subcopy">正在检查登录状态...</p>
      </div>
      <RouterView v-else />
    </main>
    <QuickGuideModal
      :visible="quickGuideVisible"
      :initial-tab="quickGuideTab"
      @update:visible="quickGuideOpen = $event"
    />
    <UserNoticeModal
      :visible="userNoticeVisible"
      :version="userNoticeVersion"
      @decline="handleDeclineUserNotice"
    />
  </div>
</template>
