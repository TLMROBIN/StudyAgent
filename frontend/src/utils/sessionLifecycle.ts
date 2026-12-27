import { ElMessage } from 'element-plus'
import type { Pinia } from 'pinia'
import type { Router } from 'vue-router'

import { useAuthStore } from '../stores/auth'
import { CAMPUS_REOPEN, SESSION_EXPIRED_EVENT, redirectToSsoLogoutIfNeeded } from './authSession'
import { forceLoginRedirect, isLoginPath } from './navigation'

let installed = false

export function installSessionLifecycle(pinia: Pinia, router: Router) {
  if (installed || typeof window === 'undefined') {
    return
  }

  installed = true
  window.addEventListener(SESSION_EXPIRED_EVENT, async (event: Event) => {
    const auth = useAuthStore(pinia)
    auth.clearSession()
    const detail = (event as CustomEvent<{ message?: string; idTokenHint?: string }>).detail
    if (detail?.message === CAMPUS_REOPEN) {
      forceLoginRedirect()
      return
    }
    // SSO 登录的用户在会话被强制清除时同样联动登出 Keycloak
    if (redirectToSsoLogoutIfNeeded(detail?.idTokenHint || '')) {
      return
    }
    const message = typeof detail?.message === 'string' && detail.message.trim()
      ? detail.message
      : '登录已过期，请重新登录'

    if (!isLoginPath(router.currentRoute.value.path)) {
      await router.replace('/login')
      if (!isLoginPath(router.currentRoute.value.path)) {
        forceLoginRedirect()
        return
      }
    }

    ElMessage.warning(message)
  })
}
