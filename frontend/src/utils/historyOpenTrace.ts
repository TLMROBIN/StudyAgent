export const HISTORY_OPEN_TRACE_HEADER = 'X-StudyAgent-History-Trace'
const RECOVERY_KEY = 'studyagent-history-open-trace'
const TRACE_ID = /^[0-9a-f]{32}$/

export class HistoryOpenTrace {
  private sequence = 0

  constructor(readonly id: string) {}

  nextRequest() {
    this.sequence += 1
    return `${this.id}.${this.sequence}`
  }
}

let activeTrace: HistoryOpenTrace | undefined

export function activeHistoryOpenTrace() {
  return activeTrace
}

export function beginHistoryOpenTrace() {
  let trace: HistoryOpenTrace | undefined
  try {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    trace = new HistoryOpenTrace(Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join(''))
  } catch { /* Diagnostics must not interrupt opening a conversation. */ }
  activeTrace = trace
  return () => {
    if (activeTrace === trace) activeTrace = undefined
  }
}

export function historyOpenTraceForUrl(url: string, trace = activeTrace) {
  if (!trace) return undefined
  try {
    const target = new URL(url, window.location.href)
    if (target.origin === window.location.origin && /^\/(?:studyagent\/)?api\//.test(target.pathname)) {
      return trace
    }
  } catch { /* Ignore malformed or unavailable URLs. */ }
  return undefined
}

export function rememberHistoryOpenRecovery(traceId?: string) {
  if (!traceId || !TRACE_ID.test(traceId)) return
  try { sessionStorage.setItem(RECOVERY_KEY, traceId) } catch { /* Optional. */ }
}

export function historyOpenRecoveryCode(): string {
  try {
    const id = sessionStorage.getItem(RECOVERY_KEY) ?? ''
    return TRACE_ID.test(id) ? id : ''
  } catch { return '' }
}

export function clearHistoryOpenRecovery() {
  try { sessionStorage.removeItem(RECOVERY_KEY) } catch { /* Optional. */ }
}
