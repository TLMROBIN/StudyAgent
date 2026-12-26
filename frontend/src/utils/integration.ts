import { ref } from 'vue'
import {
  generation,
  newGeneration,
  requireGeneration,
  clearStoredAuthTokens,
  confirmNavigationOwner,
  storeAuthTokens,
  getStoredAccessToken,
  CAMPUS_SSO_SESSION_STORAGE_KEY,
  SSO_SESSION_STORAGE_KEY,
} from './authSession'
import { frames, saveFrames, idPattern, newId, withNavigation, leaveChat, planChatLanding } from './navigation'

const api = import.meta.env.BASE_URL + 'api'
const root = '/studyagent/student'
const returnPath = /^\/(?:physics\/app(?:[?#]|$)|edusimu\/animations\/[1-9]\d*(?:#|$))/
const opaque = /^[a-zA-Z0-9_-]{42}[AEIMQUYcgkosw048]$/
export const returnLink = ref('')
export const contextETag = ref('')
export let initialChat = 0
let anchor = ''
let scroll = 0
let parent: string | null = null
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

export async function exchange(path: string, value?: unknown, method?: string) {
  const gen = generation()
  const token = getStoredAccessToken()
  const response = await fetch(api + path, {
    method: method || (value === undefined ? 'GET' : 'POST'),
    cache: 'no-store',
    credentials: 'same-origin',
    redirect: 'error',
    referrerPolicy: 'no-referrer',
    headers: {
      'X-Campus-Request': '1',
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
  if (!response.ok) throw Object.assign(new Error('无法完成操作'), { status: response.status, data })
  return { data, headers: response.headers }
}

export function link(path: string, value?: unknown, method?: string) {
  return exchange('/integration/v1/' + path, value, method)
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

async function verifyNav(nav: string, target: string, back: boolean, source: string | null = nav) {
  const { data, headers } = await link('navigation/' + nav)
  if (back) {
    if (target !== data.return_to) throw new Error('Wrong page')
    const match = /\/navigation\/([0-9a-f-]+)>; rel="up"/.exec(headers.get('Link') || '')
    parent = match && idPattern.test(match[1]) ? match[1] : null
    const list = frames()
    const pos = list.findIndex((f) => f.nav_id === nav && f.path === target)
    if (pos >= 0) {
      scroll = Math.min(1e7, Math.max(0, Number(list[pos].scroll_y) || 0))
      saveFrames(list.slice(0, pos))
    }
    anchor = target.split('#')[1] || ''
    if (parent) await verifyNav(parent, target, false)
  } else {
    if (!returnPath.test(data.return_to)) throw new Error('Invalid return')
    const incoming = await exchange('/chat/history/' + directPath(target))
    if (incoming.data.subject !== '物理' || incoming.data.is_archived) throw new Error('Invalid chat')
    if (incoming.data.has_integration_context) {
      const confirmed = await link('conversations/' + incoming.data.id + '/context')
      if (confirmed.headers.get('ETag') !== '"' + nav + '"') throw new Error('Stale context')
      expectedContext = '"' + nav + '"'
    }
    // On a loop the fresh context belongs to nav, but the surviving return
    // frame can be older. Never use a storage path as a navigation authority.
    parent = source ? nav : null
    returnNav = source
    returnLink.value = ''
    if (source) {
      if (!idPattern.test(source)) throw new Error('Invalid navigation')
      const prior = source === nav ? data : (await link('navigation/' + source)).data
      if (!returnPath.test(prior.return_to)) throw new Error('Invalid return')
      returnLink.value = withNavigation(prior.return_to, 'back_id', source)
    }
  }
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
        await exchange('/auth/logout', { refresh_token: localStorage.getItem('studyagent-refresh-token') })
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
  const nav = q.get('nav_id')
  const back = q.get('back_id')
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
        clearStoredAuthTokens()
        newGeneration()
        localStorage.removeItem(SSO_SESSION_STORAGE_KEY)
        localStorage.setItem(CAMPUS_SSO_SESSION_STORAGE_KEY, '1')
        storeAuthTokens(data.session.access_token, data.session.refresh_token)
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
        await confirmStudent()
        const source = !back && history.state?.campusNav === id ? history.state.campusReturn : id
        await verifyNav(id, target, Boolean(back), source)
      } else {
        if (url.pathname + url.search + url.hash !== target) throw new Error()
        await confirmStudent()
      }
    }
    initialChat = directPath(target)
    await exchange('/chat/history/' + initialChat)
    const state = parent && parent !== returnNav ? { campusNav: parent, campusReturn: returnNav } : null
    history.replaceState(state, '', withNavigation(target, 'nav_id', parent))
    // Keep the original loop marker until all fallible entry checks have passed.
    if (landing) saveFrames(landing.items)
    mask(false)
    return true
  } catch (err: any) {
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
    } catch {
      /* Remain covered. */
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
  parent = null
  returnNav = null
  returnLink.value = ''
  contextETag.value = ''
}

export function installIsolation() {
  const original = generation()
  const stop = () => {
    mask(true)
    window.dispatchEvent(new Event('studyagent:freeze'))
  }
  const reset = () => {
    stop()
    saveFrames([])
    location.replace(import.meta.env.BASE_URL + 'login')
  }
  window.addEventListener('storage', (e) => {
    if (e.key === 'studyagent-login-generation' || !e.key) reset()
  })
  window.addEventListener('pagehide', stop)
  window.addEventListener('pageshow', (e) => {
    if (generation() !== original) reset()
    else if (e.persisted) location.reload()
  })
  document.addEventListener('visibilitychange', async () => {
    if (document.visibilityState !== 'visible') {
      mask(true)
      return
    }
    if (generation() !== original) {
      reset()
      return
    }
    try {
      if (captured && parent) await verifyNav(parent, root + '?c=' + initialChat, false, returnNav)
      else if (getStoredAccessToken()) await exchange('/auth/me')
      requireGeneration(original)
      mask(false)
      window.dispatchEvent(new Event('studyagent:visible'))
    } catch {
      stop()
      location.reload()
    }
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
  const key = JSON.stringify([source, target, parent])
  const request_id = openIds.get(key) || newId()
  openIds.set(key, request_id)
  try {
    const { data, headers } = await link('open', { source, target, request_id, return_to, parent_id: parent })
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
