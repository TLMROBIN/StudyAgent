import { createRouter, createWebHistory } from 'vue-router'

import { entered } from '../utils/integration'
import pinia from '../pinia'
import { useAuthStore } from '../stores/auth'
import { forceLoginRedirect } from '../utils/navigation'

const AdminDashboard = () => import('../views/AdminDashboard.vue')
const AdminFeedback = () => import('../views/AdminFeedback.vue')
const AgentConfig = () => import('../views/AgentConfig.vue')
const AgentRoleManage = () => import('../views/AgentRoleManage.vue')
const AuditLogs = () => import('../views/AuditLogs.vue')
const ConversationArchive = () => import('../views/ConversationArchive.vue')
const KnowledgeManage = () => import('../views/KnowledgeManage.vue')
const Login = () => import('../views/Login.vue')
const ModelManage = () => import('../views/ModelManage.vue')
const StudentChat = () => import('../views/StudentChat.vue')
const SystemConfig = () => import('../views/SystemConfig.vue')
const StudentFeedback = () => import('../views/StudentFeedback.vue')
const StudentGrowth = () => import('../views/StudentGrowth.vue')
const UserManage = () => import('../views/UserManage.vue')

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/', redirect: '/student' },
    { path: '/login', component: Login, meta: { public: true } },
    { path: '/student', component: StudentChat, meta: { requiresAuth: true, roles: ['student'], chat: true } },
    { path: '/student/feedback', component: StudentFeedback, meta: { requiresAuth: true, roles: ['student'] } },
    { path: '/student/growth', component: StudentGrowth, meta: { requiresAuth: true, roles: ['student'] } },
    { path: '/teacher/chat', component: StudentChat, meta: { requiresAuth: true, roles: ['teacher'], chat: true } },
    { path: '/teacher/feedback', component: StudentFeedback, meta: { requiresAuth: true, roles: ['teacher'] } },
    { path: '/teacher/growth', component: StudentGrowth, meta: { requiresAuth: true, roles: ['teacher'] } },
    { path: '/admin', component: AdminDashboard, meta: { requiresAuth: true, roles: ['admin', 'teacher'] } },
    { path: '/admin/knowledge', component: KnowledgeManage, meta: { requiresAuth: true, roles: ['admin', 'teacher'] } },
    { path: '/admin/feedback', component: AdminFeedback, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/conversations', component: ConversationArchive, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/audit', component: AuditLogs, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/agent', component: AgentConfig, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/roles', component: AgentRoleManage, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/models', component: ModelManage, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/system-config', component: SystemConfig, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/admin/users', component: UserManage, meta: { requiresAuth: true, roles: ['admin'] } },
    { path: '/:pathMatch(.*)*', redirect: '/login' },
  ],
})

router.beforeEach(async (to, from) => {
  if (from.matched.length && (to.query.handoff_id || to.query.back_id || to.query.nav_id) && to.fullPath !== from.fullPath) {
    window.location.replace(router.resolve(to).href)
    return false
  }
  if (!entered() && (to.query.handoff_id || to.query.back_id || to.query.nav_id)) return false
  const auth = useAuthStore(pinia)

  if (to.meta.public) {
    if (to.path === '/login' && auth.initialized && auth.user) {
      return auth.user.role === 'student' ? '/student' : '/admin'
    }
    return true
  }

  const isAuthenticated = await auth.ensureSessionReady()

  if (to.meta.requiresAuth && !isAuthenticated) {
    forceLoginRedirect()
    return false
  }
  const roles = to.meta.roles as string[] | undefined
  if (roles && auth.user && !roles.includes(auth.user.role)) {
    return auth.user.role === 'student' ? '/student' : '/admin'
  }
  return true
})

export default router
