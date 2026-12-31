import { defineStore } from 'pinia'

import { api } from '../utils/api'
import {
  clearStoredAuthTokens,
  confirmNavigationOwner,
  generation,
  newGeneration,
  requireGeneration,
  getStoredAccessToken,
  getStoredIdTokenHint,
  getStoredRefreshToken,
  isCampusSsoSession,
  redirectToSsoLogoutIfNeeded,
  resetSessionExpiredState,
} from '../utils/authSession'
import { clearGrowthReturnState } from '../utils/questionProfile'
import { clearPreferredRoleMemory } from '../utils/preferredRole'

export interface UserInfo {
  id: number
  username: string
  full_name: string
  role: 'student' | 'teacher' | 'admin'
  must_change_password: boolean
  chat_banned?: boolean
  chat_banned_until?: string | null
  chat_ban_reason?: string | null
  chat_ban_message?: string | null
  user_notice_accepted_version?: string | null
  user_notice_accepted_at?: string | null
  current_user_notice_version?: string
  must_accept_user_notice?: boolean
}

let sessionReadyPromise: Promise<boolean> | null = null

export const useAuthStore = defineStore('auth', {
  state: () => ({
    accessToken: getStoredAccessToken(),
    refreshToken: getStoredRefreshToken(),
    user: null as UserInfo | null,
    initialized: false,
  }),
  actions: {
    clearSession() {
      this.accessToken = ''
      this.refreshToken = ''
      this.user = null
      this.initialized = true
      clearGrowthReturnState()
      clearPreferredRoleMemory()
      clearStoredAuthTokens()
    },
    async ensureSessionReady() {
      if (this.initialized) {
        return Boolean(this.accessToken && this.user)
      }
      if (sessionReadyPromise) {
        return sessionReadyPromise
      }
      const gen = generation()
      sessionReadyPromise = (async () => {
        if (!this.accessToken) {
          this.user = null
          this.initialized = true
          return false
        }
        try {
          await this.fetchProfile({ skipAuthRedirect: true })
          return true
        } catch {
          if (gen === generation()) this.clearSession()
          return false
        } finally {
          this.initialized = true
          sessionReadyPromise = null
        }
      })()
      return sessionReadyPromise
    },
    async fetchProfile(options: { skipAuthRedirect?: boolean } = {}) {
      if (!this.accessToken) {
        this.user = null
        return
      }
      const gen = generation()
      const { data } = await api.get<UserInfo>('/auth/me', {
        skipAuthRedirect: options.skipAuthRedirect,
      })
      requireGeneration(gen)
      confirmNavigationOwner(data.id)
      this.user = data
    },
    async changePassword(currentPassword: string, newPassword: string) {
      await api.post('/auth/change-password', {
        current_password: currentPassword,
        new_password: newPassword,
      })
      this.clearSession()
      resetSessionExpiredState()
    },
    async acceptUserNotice(version: string) {
      const { data } = await api.post<UserInfo>('/auth/user-notice/accept', { version })
      this.user = data
      return data
    },
    async logout(): Promise<boolean> {
      const idTokenHint = getStoredIdTokenHint()
      const campus = isCampusSsoSession()
      const gen = newGeneration('logout')
      try {
        const refreshToken = getStoredRefreshToken()
        await api.post('/auth/logout', { refresh_token: refreshToken }, { skipAuthRedirect: true })
      } catch (error: any) {
        if (generation() === gen && (!error?.response || error.response.status >= 500)) {
          localStorage.setItem('studyagent-logout-pending', gen)
          window.addEventListener('online', () => location.reload(), { once:true })
        }
      } finally {
        if (generation() !== gen) return false
        if (localStorage.getItem('studyagent-logout-pending')) {
          this.accessToken = this.refreshToken = ''
          this.user = null
          document.documentElement.classList.add('campus-locked')
          return true
        }
        this.clearSession()
        resetSessionExpiredState()
      }
      // SSO 登录的用户联动登出 Keycloak；返回 true 表示已触发整页跳转
      return !campus && redirectToSsoLogoutIfNeeded(idTokenHint)
    },
  },
})
