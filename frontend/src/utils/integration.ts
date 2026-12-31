import { ref } from 'vue'
import {
  generation,
  GENERATION_KEY,
  AUTH_BOUNDARY_KEY,
  authBoundarySeq,
  syncNavigationBoundary,
  isBoundaryGeneration,
  ACCESS_TOKEN_STORAGE_KEY,
  navigationOwner,
  newGeneration,
  requireGeneration,
  clearSessionHints,
  clearStoredAuthTokens,
  confirmNavigationOwner,
  storeAuthTokens,
  getStoredAccessToken,
  getStoredRefreshToken,
  CAMPUS_REOPEN,
  isCampusSessionInvalidated,
  isCampusSsoSession,
  notifySessionExpired,
  rememberCampusReopen,
  CAMPUS_SSO_SESSION_STORAGE_KEY,
  SSO_SESSION_STORAGE_KEY,
} from './authSession'
import { frames, saveFrames, idPattern, newId, withNavigation, leaveChat, planChatLanding } from './navigation'
import { api as sessionApi } from './api'
import { clearAllTeachBackStorage } from './teachBack'
import { HISTORY_OPEN_TRACE_HEADER, activeHistoryOpenTrace, historyOpenTraceForUrl, type HistoryOpenTrace } from './historyOpenTrace'

const api = import.meta.env.BASE_URL + 'api'
const root = '/studyagent/student'
const returnPath = /^\/(?:physics\/app(?:[?#]|$)|edusimu\/animations\/[1-9]\d*(?:#|$))/
const opaque = /^[a-zA-Z0-9_-]{42}[AEIMQUYcgkosw048]$/
export const returnLink = ref('')
export const contextETag = ref('')
export let initialChat = 0
let anchor = ''
let scroll = 0
let contextNav: string | null = null
let returnNav: string | null = null
let expectedContext = ''
let locked = false
let captured = false
export const isMasked = () => locked
export const entered = () => captured

function mask(on: boolean) {
  locked = on
  document.documentElement.classList.toggle('campus-locked', on)
}

export async function exchange(path: string, value?: unknown, method?: string, opening = activeHistoryOpenTrace()) {
  const gen = generation()
  const token = getStoredAccessToken()
  const historyTrace = opening && historyOpenTraceForUrl(api + path, opening)
  const response = await fetch(api + path, {
    method: method || (value === undefined ? 'GET' : 'POST'),
    cache: 'no-store',
    credentials: 'same-origin',
    redirect: 'error',
    referrerPolicy: 'no-referrer',
    headers: {
      'X-Campus-Request': '1',
      ...(historyTrace ? { [HISTORY_OPEN_TRACE_HEADER]: historyTrace.nextRequest() } : {}),
      ...(path.includes('/images/') && contextETag.value ? { 'If-Match': contextETag.value } : {}),
      ...(path.endsWith('/context') && expectedContext ? { 'If-Match': expectedContext } : {}),
      ...(token ? { Authorization: 'Bearer ' + token } : {}),
      ...(value === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    body: value === undefined ? undefined : JSON.stringify(value),
  })
  requireGeneration(gen)
  const data =
    response.ok && response.headers.get('content-type')?.startsWith('image/')
      ? await response.blob()
      : await response.json()
  requireGeneration(gen)
  if (!response.ok) {
    if (response.status === 401 && isCampusSessionInvalidated(data)) {
      notifySessionExpired(CAMPUS_REOPEN, historyTrace?.id)
    }
    throw Object.assign(new Error('无法完成操作'), { status: response.status, data })
  }
  return { data, headers: response.headers }
}

export function link(path: string, value?: unknown, method?: string, opening?: HistoryOpenTrace) {
  return exchange('/integration/v1/' + path, value, method, opening)
}

function fail(text: string, retry = false) {
  mask(true)
  const pane = document.createElement('main')
  pane.className = 'campus-stop'
  pane.textContent = text
  if (retry) {
    const button = document.createElement('button')
    button.textContent = '重试'
    button.onclick = () => location.reload()
    pane.appendChild(button)
  }
  const exit = document.createElement('button')
  exit.textContent = '返回登录页'
  exit.onclick = () => location.replace(import.meta.env.BASE_URL + 'login')
  pane.appendChild(exit)
  document.body.appendChild(pane)
  return false
}

function login(resume: string) {
  if (!opaque.test(resume)) throw new Error('Invalid recovery')
  location.replace(api + '/auth/oidc/login?resume=' + resume)
  return false
}

function directPath(path: string) {
  const match = /^\/studyagent\/student\?c=([1-9][0-9]{0,15})(?:#msg-([1-9][0-9]*))?$/.exec(path)
  if (!match || !Number.isSafeInteger(Number(match[1]))) throw new Error('Invalid chat')
  return Number(match[1])
}

async function verifyNav(
  nav: string, target: string, back: boolean, source: string | null = nav, stillCurrent = () => true,
) {
  const { data, headers } = await link('navigation/' + nav)
  if (back) {
    if (target !== data.return_to) throw new Error('Wrong page')
    const match = /\/navigation\/([0-9a-f-]+)>; rel="up"/.exec(headers.get('Link') || '')
    source = match && idPattern.test(match[1]) ? match[1] : null
  } else if (!returnPath.test(data.return_to)) throw new Error('Invalid return')

  const cid = directPath(target)
  const incoming = await exchange('/chat/history/' + cid)
  if (incoming.data.id !== cid || incoming.data.subject !== '物理' || incoming.data.is_archived)
    throw new Error('Invalid chat')
  // An outbound frame authenticates the destination, not the current material.
  // On return, pin the context ETag of that owned conversation independently.
  let context = back ? null : nav
  if (incoming.data.has_integration_context) {
    const confirmed = await link('conversations/' + cid + '/context')
    const tag = confirmed.headers.get('ETag') || ''
    const id = tag.slice(1, -1)
    if (!idPattern.test(id) || tag !== '"' + id + '"' || (context && context !== id))
      throw new Error('Stale context')
    context = id
    expectedContext = tag
  }

  let href = ''
  if (source) {
    if (!idPattern.test(source)) throw new Error('Invalid navigation')
    const prior = source === nav ? data : (await link('navigation/' + source)).data
    if (!returnPath.test(prior.return_to)) throw new Error('Invalid return')
    href = withNavigation(prior.return_to, 'back_id', source)
  }
  if (!stillCurrent()) return
  if (back) {
    const list = frames()
    const pos = list.findIndex((f) => f.nav_id === nav && f.path === target)
    if (pos >= 0) {
      scroll = Math.min(1e7, Math.max(0, Number(list[pos].scroll_y) || 0))
      saveFrames(list.slice(0, pos))
    }
    anchor = target.split('#')[1] || ''
  }
  contextNav = context
  returnNav = source
  returnLink.value = href
}

async function confirmStudent() {
  const { data } = await exchange('/auth/me')
  if (data.role !== 'student' || !Number.isSafeInteger(data.id)) throw new Error('Invalid profile')
  confirmNavigationOwner(data.id)
}

export async function captureEntry() {
  try {
    const pending = localStorage.getItem('studyagent-logout-pending')
    if (pending && pending === generation()) {
      mask(true)
      try {
        await exchange('/auth/logout', { refresh_token: getStoredRefreshToken() })
      } catch (e: any) {
        if (e.status !== 401) return fail('等待联网完成退出。', true)
      }
      requireGeneration(pending)
      clearStoredAuthTokens()
      localStorage.removeItem('studyagent-logout-pending')
      location.replace(import.meta.env.BASE_URL + 'login')
      return false
    }
    if (pending) localStorage.removeItem('studyagent-logout-pending')
  } catch {
    return fail('请使用允许本地存储的浏览器登录。')
  }
  const url = new URL(location.href)
  const q = url.searchParams
  const ticket = q.get('handoff_id')
  const stale = syncNavigationBoundary(Boolean(ticket))
  if (stale && (history.state?.campusNav || history.state?.campusReturn)) history.replaceState(null, '')
  let nav = q.get('nav_id')
  let back = q.get('back_id')
  const hasKeys = ['handoff_id', 'return_to', 'nav_id', 'back_id'].some((k) => q.has(k))
  captured = hasKeys || (url.pathname === root && q.has('c'))
  if (!captured) return true
  mask(true)
  let target = root
  let landing: ReturnType<typeof planChatLanding> | undefined
  try {
    if (url.pathname !== root || url.href.length > 4096) throw new Error()
    if (ticket) {
      const path = q.get('return_to')
      if (
        !nav ||
        !idPattern.test(nav) ||
        !opaque.test(ticket) ||
        !path ||
        url.hash ||
        url.search !== '?handoff_id=' + ticket + '&nav_id=' + nav + '&return_to=' + encodeURIComponent(path)
      )
        throw new Error()
      const { data } = await link('handoffs/' + ticket + '/consume', {
        consume_id: nav,
        nav_id: nav,
        target_path: root,
        return_to: path,
      })
      if (data.nav_id !== nav || path !== data.return_to || !directPath(data.path)) throw new Error()
      if (data.session) {
        if (data.session.app !== 'studyagent') throw new Error()
        // Overwrite the pair directly so renewal never emits a token removal.
        clearSessionHints()
        localStorage.removeItem(SSO_SESSION_STORAGE_KEY)
        localStorage.setItem(CAMPUS_SSO_SESSION_STORAGE_KEY, '1')
        storeAuthTokens(data.session.access_token, data.session.refresh_token)
        newGeneration()
      }
      target = data.path
      await confirmStudent()
      landing = planChatLanding(directPath(target), nav, path)
      await verifyNav(nav, target, false, landing.source)
    } else {
      target = root + '?c=' + q.get('c') + url.hash
      directPath(target)
      if (hasKeys) {
        const key = back ? 'back_id' : 'nav_id'
        const id = back || nav
        if (
          !id ||
          !idPattern.test(id) ||
          withNavigation(target, key, id) !== url.pathname + url.search + url.hash
        )
          throw new Error()
        // Discard the old source before any request, including an OIDC
        // resume. The chat itself still requires independent verification.
        if (stale) {
          history.replaceState(null, '', target)
          nav = back = null
        }
      } else if (url.pathname + url.search + url.hash !== target) throw new Error()
      await confirmStudent()
      const id = back || nav
      if (id) {
        let source = id
        if (!back) {
          const stack = frames()
          const top = stack[stack.length - 1]
          if (history.state?.campusNav === id) source = history.state.campusReturn
          else if (top && !stack.some(f => f.nav_id === id) && ['hsp', 'edusimu'].includes(top.source_app))
            source = top.nav_id // A surviving loop parent still needs a server lookup.
        }
        await verifyNav(id, target, Boolean(back), source)
      }
    }
    initialChat = directPath(target)
    await exchange('/chat/history/' + initialChat)
    // Keep back_id on a returned page so even a new document with no
    // history.state can recover the verified parent from Link rel="up".
    const state = contextNav && contextNav !== returnNav ? { campusNav: contextNav, campusReturn: returnNav } : null
    const address = back ? withNavigation(target, 'back_id', back)
      : withNavigation(target, 'nav_id', returnNav ? contextNav : null)
    history.replaceState(state, '', address)
    // Keep the original loop marker until all fallible entry checks have passed.
    if (landing) saveFrames(landing.items)
    mask(false)
    return true
  } catch (err: any) {
    if (isCampusSessionInvalidated(err.data) || err.data?.error === 'sso_expired'
      || (isCampusSsoSession() && [401, 409, 410].includes(err.status))) {
      notifySessionExpired(CAMPUS_REOPEN)
      return fail(CAMPUS_REOPEN)
    }
    try {
      if (err.data?.resume && ['login_required', 'identity_mismatch'].includes(err.data.error)) {
        if (err.status === 409 && err.data.error === 'identity_mismatch') {
          newGeneration('switch')
          clearStoredAuthTokens()
          localStorage.removeItem(SSO_SESSION_STORAGE_KEY)
        }
        return login(err.data.resume)
      }
      if (!ticket && (err.status === 401 || (err.status === 404 && hasKeys))) {
        const { data } = await link('resume', { target_path: target, nav_id: nav, back_id: back })
        return login(data.resume)
      }
      if (!ticket && nav && err.data?.error === 'flow_expired') {
        await exchange('/chat/history/' + directPath(target))
        location.replace(target)
        return false
      }
    } catch (recovery: any) {
      if (recovery.data?.error === 'sso_expired') {
        notifySessionExpired(CAMPUS_REOPEN)
        return fail(CAMPUS_REOPEN)
      }
      if (recovery.data?.error === 'identity_unbound') err = recovery
    }
    if (ticket && nav && err.status && err.status < 500 && err.status !== 429)
      saveFrames(frames().filter((f) => f.nav_id !== nav))
    return fail(
      err.data?.message || '无法确认本人的学习记录，请返回原页重新打开。',
      !err.status || err.status >= 500 || err.status === 429,
    )
  }
}

export function restorePosition(area: HTMLElement | null) {
  const id = anchor || location.hash.slice(1)
  if (/^msg-[1-9]\d*$/.test(id)) document.getElementById(id)?.scrollIntoView({ block: 'center' })
  else if (area && scroll) area.scrollTop = scroll
  anchor = ''
  scroll = 0
}

export function leaveEntry() {
  if (captured) history.replaceState(null, '', root)
  captured = false
  expectedContext = ''
  initialChat = 0
  contextNav = null
  returnNav = null
  returnLink.value = ''
  contextETag.value = ''
}

export function installIsolation() {
  let original = generation()
  const campusTab = isCampusSsoSession()
  const baselineBoundarySeq = authBoundarySeq()
  let revision = 0
  let boundaryCrossed = false
  const stop = () => {
    mask(true)
    window.dispatchEvent(new Event('studyagent:freeze'))
  }
  const reset = () => {
    const first = !boundaryCrossed
    boundaryCrossed = true
    ++revision
    if (first) {
      stop()
      clearAllTeachBackStorage()
    }
    saveFrames([])
    returnLink.value = ''
    returnNav = null
    if (first && campusTab) rememberCampusReopen()
    if (first) location.replace(import.meta.env.BASE_URL + 'login')
  }
  if (syncNavigationBoundary()) return reset()
  const crossed = () => {
    if (!boundaryCrossed && authBoundarySeq() === baselineBoundarySeq) return false
    reset()
    return true
  }
  const resume = async (changed: boolean, campusChecked = false) => {
    if (crossed()) return
    const check = ++revision
    const stillCurrent = () => !crossed() && check === revision
    const gen = generation()
    try {
      if (changed) {
        const owner = navigationOwner()
        if (!owner || !gen || isBoundaryGeneration(gen) || !getStoredAccessToken()
          || localStorage.getItem('studyagent-logout-pending') === gen) return reset()
        stop()
        const { data } = await exchange('/auth/me')
        if (!stillCurrent()) return
        if (data.role !== 'student' || !Number.isSafeInteger(data.id) || String(data.id) !== owner)
          return reset()
      } else if (captured && contextNav) {
        await verifyNav(contextNav, root + '?c=' + initialChat, false, returnNav, stillCurrent)
      } else if (!campusChecked && getStoredAccessToken()) {
        await exchange('/auth/me')
      }
      if (!stillCurrent()) return
      requireGeneration(gen)
      original = gen
      if (document.visibilityState !== 'hidden') {
        mask(false)
        window.dispatchEvent(new Event('studyagent:visible'))
      }
    } catch {
      if (!stillCurrent() || gen !== generation()) return
      if (changed) return reset()
      stop()
      location.reload()
    }
  }
  let campusProbe: Promise<unknown> | undefined
  let lastCampusProbe = 0
  const checkCampus = () => {
    if (!campusTab || !getStoredAccessToken() || crossed()) return Promise.resolve()
    if (campusProbe) return campusProbe
    if (Date.now() - lastCampusProbe < 1500) return Promise.resolve()
    lastCampusProbe = Date.now()
    campusProbe = sessionApi.get('/auth/me').finally(() => { campusProbe = undefined })
    return campusProbe
  }
  window.addEventListener('storage', (e) => {
    // A later login may already have overwritten the shared generation.
    if (e.key === null || (e.key === GENERATION_KEY && (!e.newValue || isBoundaryGeneration(e.newValue)))
      || (e.key === AUTH_BOUNDARY_KEY && Number(e.newValue) > Number(e.oldValue || 0))) return reset()
    if (e.key === GENERATION_KEY || e.key === AUTH_BOUNDARY_KEY || (e.key === ACCESS_TOKEN_STORAGE_KEY && e.newValue === null))
      void resume(true)
  })
  window.addEventListener('pagehide', stop)
  window.addEventListener('pageshow', (e) => {
    if (crossed()) return
    if (generation() !== original) void resume(true)
    else if (e.persisted) location.reload()
  })
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') {
      lastCampusProbe = 0
      mask(true)
      return
    }
    if (!campusTab || generation() !== original) {
      void resume(generation() !== original)
      return
    }
    void checkCampus().then(
      () => resume(false, true),
      () => { if (document.visibilityState === 'visible' && generation() === original) void resume(false) },
    )
  })
  window.addEventListener('blur', () => { lastCampusProbe = 0 })
  window.addEventListener('focus', () => {
    if (!campusTab || document.visibilityState === 'hidden') return
    if (generation() !== original) void resume(true)
    else void checkCampus().catch(() => { /* The auth interceptor handles invalidation. */ })
  })
}

const openIds = new Map<string, string>()
let opening = false
export async function openResource(
  conversation_id: number,
  message_id: number,
  target: any,
  scroll_y: number,
) {
  if (opening || locked) return
  opening = true
  const source = { kind: 'chat', conversation_id, message_id }
  const return_to = root + '?c=' + conversation_id + '#msg-' + message_id
  const key = JSON.stringify([source, target, returnNav])
  const request_id = openIds.get(key) || newId()
  openIds.set(key, request_id)
  try {
    const { data, headers } = await link('open', { source, target, request_id, return_to, parent_id: returnNav })
    if (locked) return
    const dest = new URL(data.url)
    const canonical = headers.get('Content-Location') || location.origin + root
    if (
      canonical !== dest.origin + root ||
      dest.username ||
      dest.password ||
      dest.hash ||
      dest.searchParams.get('nav_id') !== data.nav_id ||
      dest.searchParams.get('return_to') !== return_to ||
      !idPattern.test(data.nav_id)
    )
      throw new Error('Invalid target')
    leaveChat(conversation_id, {
      nav_id: data.nav_id,
      source_app: 'studyagent',
      path: return_to,
      title: '返回答疑',
      filters: {},
      scroll_y: Math.min(1e7, Math.max(0, Math.round(scroll_y))),
      anchor: 'msg-' + message_id,
      created_at: Date.now(),
    })
    location.replace(data.url)
  } catch (err: any) {
    if (err.status && err.status < 500 && err.status !== 429) openIds.delete(key)
    throw err
  } finally {
    opening = false
  }
}
