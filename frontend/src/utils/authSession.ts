import { clearFeedbackDrafts } from './feedbackDraft'
import { clearAllTeachBackStorage } from './teachBack'
import { clearHistoryOpenRecovery, rememberHistoryOpenRecovery } from './historyOpenTrace'

export const ACCESS_TOKEN_STORAGE_KEY = 'studyagent-access-token'
export const REFRESH_TOKEN_STORAGE_KEY = 'studyagent-refresh-token'
export const ID_TOKEN_HINT_STORAGE_KEY = 'studyagent-id-token-hint'
export const SSO_SESSION_STORAGE_KEY = 'studyagent-sso-session'
export const CAMPUS_SSO_SESSION_STORAGE_KEY = 'studyagent-campus-sso-session'
export const SESSION_EXPIRED_EVENT = 'studyagent:session-expired'
export const CAMPUS_REOPEN = '请从学校中控重新打开'
const CAMPUS_REOPEN_KEY = 'studyagent-campus-reopen'
export const AUTH_BOUNDARY_EVENT = 'studyagent:auth-boundary'

function buildSsoLogoutUrl(idTokenHint = ''): string {
  const origin = window.location.origin
  const logoutUrl = new URL('/auth/realms/school-platform/protocol/openid-connect/logout', origin)
  logoutUrl.searchParams.set('client_id', 'studyagent')
  if (idTokenHint) {
    logoutUrl.searchParams.set('id_token_hint', idTokenHint)
  }
  logoutUrl.searchParams.set(
    'post_logout_redirect_uri',
    new URL('/directory-admin/api/auth/login', origin).toString(),
  )
  return logoutUrl.toString()
}

let sessionExpiredNotified = false

function storageAvailable() {
  return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined'
}

export function getStoredAccessToken(): string {
  if (!storageAvailable()) {
    return ''
  }
  return window.localStorage.getItem(ACCESS_TOKEN_STORAGE_KEY) || ''
}

export function getStoredRefreshToken(): string {
  if (!storageAvailable()) {
    return ''
  }
  return window.localStorage.getItem(REFRESH_TOKEN_STORAGE_KEY) || ''
}

export function getStoredIdTokenHint(): string {
  if (!storageAvailable()) {
    return ''
  }
  return window.localStorage.getItem(ID_TOKEN_HINT_STORAGE_KEY) || ''
}

export function isCampusSsoSession(): boolean {
  return storageAvailable() && window.localStorage.getItem(CAMPUS_SSO_SESSION_STORAGE_KEY) === '1'
}

export function storeAuthTokens(accessToken: string, refreshToken: string) {
  if (!storageAvailable()) {
    return
  }
  sessionExpiredNotified = false
  window.localStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, accessToken)
  window.localStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, refreshToken)
  // 本机网关适配（VITE_TOKEN_COOKIE=1 时构建）：平台边缘会改写 Authorization 头，
  // 令牌另存一份 cookie，由本地代理（host_frontend_gw.mjs）提升回 Authorization。
  // 远端/生产构建不带此开关，不产生此 cookie，行为不变。
  if (import.meta.env.VITE_TOKEN_COOKIE === '1') {
    document.cookie = `studyagent-token=${accessToken}; path=/; SameSite=Lax`
  }
}

export function clearSessionHints() {
  clearFeedbackDrafts()
  clearAllTeachBackStorage()
  if (!storageAvailable()) return
  window.localStorage.removeItem(ID_TOKEN_HINT_STORAGE_KEY)
  window.localStorage.removeItem(CAMPUS_SSO_SESSION_STORAGE_KEY)
}

export function clearStoredAuthTokens() {
  clearSessionHints()
  if (!storageAvailable()) return
  // Explicit logout/switch records the boundary before awaiting any request.
  if ((getStoredAccessToken() || getStoredRefreshToken()) && !isBoundaryGeneration(generation())) {
    advanceAuthBoundary()
  }
  window.localStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY)
  window.localStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY)
  if (import.meta.env.VITE_TOKEN_COOKIE === '1') {
    document.cookie = 'studyagent-token=; path=/; Max-Age=0'
  }
}

export function resetSessionExpiredState() {
  sessionExpiredNotified = false
}

// SSO 登录的用户退出时联动登出 Keycloak；返回 true 表示已触发跳转，调用方不应再做本地路由跳转
export function redirectToSsoLogoutIfNeeded(idTokenHint = ''): boolean {
  if (!storageAvailable()) {
    return false
  }
  if (!window.localStorage.getItem(SSO_SESSION_STORAGE_KEY)) {
    return false
  }
  window.localStorage.removeItem(SSO_SESSION_STORAGE_KEY)
  window.location.href = buildSsoLogoutUrl(idTokenHint)
  return true
}

export function notifySessionExpired(message = '登录已过期，请重新登录', historyTraceId?: string) {
  if (!sessionExpiredNotified) rememberHistoryOpenRecovery(historyTraceId)
  if (isCampusSsoSession()) message = CAMPUS_REOPEN
  if (message === CAMPUS_REOPEN) {
    rememberCampusReopen()
    if (!sessionExpiredNotified) newGeneration('switch')
    clearNavigation(String(authBoundarySeq()))
    if (history.state?.campusNav || history.state?.campusReturn) history.replaceState(null, '')
    localStorage.removeItem(SSO_SESSION_STORAGE_KEY)
  }
  const idTokenHint = getStoredIdTokenHint()
  clearStoredAuthTokens()
  if (typeof window === 'undefined' || sessionExpiredNotified) {
    return
  }
  sessionExpiredNotified = true
  window.dispatchEvent(new CustomEvent<{ message: string; idTokenHint: string }>(SESSION_EXPIRED_EVENT, {
    detail: { message, idTokenHint },
  }))
}

export function isCampusSessionInvalidated(data: any): boolean {
  return (data?.detail?.error || data?.error) === 'campus_session_invalidated'
}

export function rememberCampusReopen() {
  try { sessionStorage.setItem(CAMPUS_REOPEN_KEY, '1') } catch { /* Optional. */ }
}

export function needsCampusReopen(): boolean {
  try {
    return sessionStorage.getItem(CAMPUS_REOPEN_KEY) === '1'
  } catch { return false }
}

export const GENERATION_KEY = 'studyagent-login-generation'
export const AUTH_BOUNDARY_KEY = 'studyagent-auth-boundary-seq'
export function authBoundarySeq(): number {
  try { return Number(window.localStorage.getItem(AUTH_BOUNDARY_KEY)) } catch { return NaN }
}

export function isBoundaryGeneration(value: string) {
  return /^(logout|switch):/.test(value)
}

function advanceAuthBoundary() {
  const seq = String(authBoundarySeq() + 1)
  window.localStorage.setItem(AUTH_BOUNDARY_KEY, seq)
  clearNavigation(seq)
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
    window.dispatchEvent(new CustomEvent(AUTH_BOUNDARY_EVENT, { detail: { seq } }))
  }
}

const NAV_OWNER = 'studyagent-nav-owner'
const NAV_BOUNDARY = 'campus_learning_nav_boundary_seq'

function clearNavigation(seq: string) {
  try {
    sessionStorage.removeItem('campus_learning_nav_stack')
    sessionStorage.removeItem(NAV_OWNER)
    sessionStorage.removeItem('campus_learning_nav_owner')
    sessionStorage.setItem(NAV_BOUNDARY, seq)
  } catch { /* Optional. */ }
}

// A discarded document misses storage events. Compare before using even a
// server-verifiable nav_id, which could otherwise recreate a pre-logout link.
export function syncNavigationBoundary(pendingHandoff = false): boolean {
  const current = String(authBoundarySeq())
  try {
    const stored = sessionStorage.getItem(NAV_BOUNDARY)
    // On first entry the upstream app has already pushed its frames. Wait
    // for the handoff and profile to be verified before binding them.
    if (stored === current || (stored === null && (current === '0' || (pendingHandoff && sessionStorage.getItem(NAV_OWNER) === null)))) return false
    clearNavigation(current)
    return true
  } catch { return false }
}

export function generation() {
  try { return window.localStorage.getItem(GENERATION_KEY) || '' } catch { return '' }
}

export function navigationOwner(): string | null {
  try { return sessionStorage.getItem(NAV_OWNER) } catch { return null }
}

// Only an authenticated profile establishes the owner of this tab's stack.
export function confirmNavigationOwner(userId: number) {
  clearHistoryOpenRecovery()
  try {
    const previous = sessionStorage.getItem(NAV_OWNER)
    if (previous && previous !== String(userId)) sessionStorage.removeItem('campus_learning_nav_stack')
    sessionStorage.setItem(NAV_OWNER, String(userId))
    sessionStorage.setItem(NAV_BOUNDARY, String(authBoundarySeq()))
    sessionStorage.removeItem(CAMPUS_REOPEN_KEY)
  } catch { /* Optional. */ }
}

export function newGeneration(reason: 'login' | 'switch' | 'logout' = 'login') {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  // Other tabs must not authenticate a logout with the still-valid old
  // bearer while the logout request is in flight.
  const id = (reason === 'login' ? '' : reason + ':') + Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  localStorage.setItem(GENERATION_KEY, id)
  clearAllTeachBackStorage()
  if (reason !== 'login') advanceAuthBoundary()
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith('studyagent:pending-chat:') || key.startsWith('studyagent:last-conversation:')) localStorage.removeItem(key)
  }
  return id
}

export function requireGeneration(id: string) {
  if (generation() !== id) throw new DOMException('Session changed', 'AbortError')
}
