// 部署在子路径（WEB_BASE_PATH=/studyagent/）时，登录页必须相对 BASE_URL 解析，
// 否则会跳到根路径 /login，再由 SPA 兜底路由回到 /studyagent/*，形成登录循环。
const loginPath = `${import.meta.env.BASE_URL}login`

export function forceLoginRedirect() {
  if (typeof window === 'undefined') {
    return
  }
  if (window.location.pathname !== loginPath) {
    window.location.replace(loginPath)
  }
}

export function isLoginPath(path: string) {
  return path === '/login' || path === loginPath
}

export const navKey = 'campus_learning_nav_stack'
export const idPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

export function newId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
}

export type Frame = {
  nav_id: string, source_app: string, path: string, title: string, filters: Record<string, unknown>,
  scroll_y: number, anchor: string, created_at: number
}

export function frames(): Frame[] {
  try {
    const stack = JSON.parse(sessionStorage.getItem(navKey) || 'null')
    if (stack?.v !== 1 || !Array.isArray(stack.frames)) return []
    return stack.frames.filter((f: Frame) => f && idPattern.test(f.nav_id) && typeof f.path === 'string'
      && f.created_at <= Date.now() && Date.now() - f.created_at < 7200000).slice(-5)
  } catch { return [] }
}

export function saveFrames(items: Frame[]) {
  try { sessionStorage.setItem(navKey, JSON.stringify({ v: 1, frames: items.slice(-5) })) } catch { /* Server has the last hop. */ }
}

function chatIndex(list: Frame[], conversationId: number) {
  return list.findIndex((f) => {
    if (f.source_app !== 'studyagent' || !f.path.startsWith('/studyagent/student?')) return false
    const query = new URLSearchParams(f.path.split('#')[0].split('?')[1])
    return (query.get('c') || query.get('conversation_id')) === String(conversationId)
  })
}

export function leaveChat(conversationId: number, current: Frame) {
  const list = frames()
  const index = chatIndex(list, conversationId)
  saveFrames([...(index < 0 ? list : list.slice(0, index)), current])
}

export function planChatLanding(conversationId: number, nav: string, path: string) {
  const list = frames()
  const index = chatIndex(list, conversationId)
  if (index >= 0) {
    return { items: list.slice(0, index), source: list[index - 1]?.nav_id || null }
  }
  const top = list[list.length - 1]
  if (top?.nav_id !== nav || top.path !== path) {
    const practice = path.startsWith('/physics/')
    list.push({
      nav_id: nav, source_app: practice ? 'hsp' : 'edusimu', path,
      title: practice ? '返回练习' : '返回动画', filters: {}, scroll_y: 0,
      anchor: path.split('#')[1] || '', created_at: Date.now(),
    })
  }
  return { items: list.slice(-5), source: nav }
}

export function withNavigation(path: string, key: 'nav_id'|'back_id', id: string | null) {
  if (!id) return path
  if (!idPattern.test(id)) throw new Error('Invalid navigation')
  const url = new URL(path, location.origin)
  if (url.origin !== location.origin) throw new Error('Invalid origin')
  return url.pathname + url.search + (url.search ? '&' : '?') + key + '=' + id + url.hash
}
