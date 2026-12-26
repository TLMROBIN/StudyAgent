import type {
  ChatMessageRead,
  ChatModelOption,
  TeachBackMode,
  TeachBackSummary,
  TeachBackTarget,
  TeachBackTurn,
} from './api'

export interface TeachBackTargetOption {
  value: TeachBackTarget
  label: string
  hint: string
}

export const TEACH_BACK_TARGET_OPTIONS: ReadonlyArray<TeachBackTargetOption> = [
  {
    value: 'reason',
    label: '为什么能这样判断',
    hint: '说清根据哪条已知条件或相互作用，推出这一步判断',
  },
  {
    value: 'relation',
    label: '这个关系为什么能用',
    hint: '说清公式里每个量指谁，以及这里为什么满足适用条件',
  },
  {
    value: 'diagram',
    label: '图里哪条信息有用',
    hint: '说清原图里的标注、对象或方向与这一步的联系',
  },
]

export const TEACH_BACK_DRAFT_PREFIX = 'studyagent:teach-back-draft:v1'
export const TEACH_BACK_PENDING_PREFIX = 'studyagent:teach-back-pending:v1'
const TEACH_BACK_EXIT_PREFIX = 'studyagent:teach-back-exit:v1'

export interface TeachBackPendingPointer {
  requestId: string
  conversationId: number
  episodeId: string
  expectedVersion: number
}

export interface TeachBackExitPointer {
  generation: string
  episodeId: string
  requestId: string | null
  version: number
  reason: 'manual' | 'stuck' | 'disabled'
}

export interface TeachBackEpisodeGroup {
  episodeId: string
  anchorMessageId: number
  target: TeachBackTarget
  turns: TeachBackTurn[]
  isActive: boolean
  hasUnsettled: boolean
}

export interface TeachBackRetryCandidate {
  failedRequestId: string
  conversationId: number
  episodeId: string
  expectedVersion: number
  message: string
  llmModel: string
  explicitModel: boolean
  deepReasoning: boolean
  target: TeachBackTarget | null
}

const STANDALONE_HELP_PHRASES = new Set([
  '我也卡住了',
  '我卡住了',
  '卡住了',
  '不会',
  '我不会',
  '我不知道',
  '不知道',
  '讲不出来',
  '讲不下去了',
  '不想讲了',
  '返回普通答疑',
  '回到普通答疑',
  '退出讲解',
])

const NEW_TOPIC_PATTERNS = [
  /^(?:我想|我要|可以|帮我)?换(?:一|另|下)?(?:道|个)?题/,
  /^(?:我)?(?:要|想)?(?:发|传|拍|补)(?:一)?张?新(?:题)?图/,
  /^(?:换|改)问(?:别的|另一)(?:科|学科|题)/,
]

const REPHRASE_EXEMPT_PATTERN = /换个说法|换一种说法|换种说法|重新说一遍/

export function teachBackTargetLabel(target: TeachBackTarget | null | undefined): string {
  return TEACH_BACK_TARGET_OPTIONS.find((item) => item.value === target)?.label || '这一步的依据'
}

export function teachBackTargetOptionsFor(allowed: ReadonlyArray<TeachBackTarget> | undefined): TeachBackTargetOption[] {
  if (!Array.isArray(allowed) || !allowed.length) return []
  const allowedSet = new Set(allowed)
  return TEACH_BACK_TARGET_OPTIONS.filter((item) => allowedSet.has(item.value))
}

export function isValidStudentStorageId(userId: unknown): userId is number {
  return typeof userId === 'number' && Number.isSafeInteger(userId) && userId > 0
}

export function buildTeachBackDraftKey(
  userId: unknown,
  subject: string,
  conversationId: number | null,
  episodeId: string | null,
): string {
  if (!isValidStudentStorageId(userId) || !conversationId || !episodeId) return ''
  return `${TEACH_BACK_DRAFT_PREFIX}:${userId}:${subject}:conversation-${conversationId}:${episodeId}`
}

export function buildTeachBackPendingKey(userId: unknown): string {
  if (!isValidStudentStorageId(userId)) return ''
  return `${TEACH_BACK_PENDING_PREFIX}:${userId}`
}

function sessionStore(): Storage | null {
  try {
    return typeof window !== 'undefined' && typeof window.sessionStorage !== 'undefined'
      ? window.sessionStorage
      : null
  } catch {
    return null
  }
}

export function readTeachBackDraft(key: string): { value: string; storageAvailable: boolean } {
  if (!key) return { value: '', storageAvailable: Boolean(sessionStore()) }
  const store = sessionStore()
  if (!store) return { value: '', storageAvailable: false }
  try {
    return { value: store.getItem(key) || '', storageAvailable: true }
  } catch {
    return { value: '', storageAvailable: false }
  }
}

export function writeTeachBackDraft(key: string, value: string): boolean {
  if (!key) return false
  const store = sessionStore()
  if (!store) return false
  try {
    if (value.trim()) {
      store.setItem(key, value)
    } else {
      store.removeItem(key)
    }
    return true
  } catch {
    return false
  }
}

export function clearTeachBackDraft(key: string) {
  if (!key) return
  const store = sessionStore()
  if (!store) return
  try {
    store.removeItem(key)
  } catch {
    // Restricted WebView.
  }
}

export function readTeachBackPending(userId: unknown): TeachBackPendingPointer | null {
  const key = buildTeachBackPendingKey(userId)
  if (!key) return null
  const store = sessionStore()
  if (!store) return null
  try {
    const parsed = JSON.parse(store.getItem(key) || 'null') as Record<string, unknown> | null
    if (
      !parsed
      || typeof parsed.requestId !== 'string'
      || !parsed.requestId
      || parsed.requestId.length > 64
      || typeof parsed.conversationId !== 'number'
      || !Number.isSafeInteger(parsed.conversationId)
      || typeof parsed.episodeId !== 'string'
      || !parsed.episodeId
      || typeof parsed.expectedVersion !== 'number'
      || !Number.isInteger(parsed.expectedVersion)
    ) {
      return null
    }
    return {
      requestId: parsed.requestId,
      conversationId: parsed.conversationId,
      episodeId: parsed.episodeId,
      expectedVersion: parsed.expectedVersion,
    }
  } catch {
    return null
  }
}

export function saveTeachBackPending(userId: unknown, pointer: TeachBackPendingPointer | null): boolean {
  const key = buildTeachBackPendingKey(userId)
  if (!key) return false
  const store = sessionStore()
  if (!store) return false
  try {
    if (pointer) {
      store.setItem(key, JSON.stringify(pointer))
    } else {
      store.removeItem(key)
    }
    return true
  } catch {
    return false
  }
}

export function buildTeachBackExitKey(userId: unknown, conversationId: number): string {
  if (!isValidStudentStorageId(userId) || !Number.isSafeInteger(conversationId) || conversationId < 1) return ''
  return `${TEACH_BACK_EXIT_PREFIX}:${userId}:${conversationId}`
}

export function readTeachBackExit(key: string): TeachBackExitPointer | null {
  if (!key) return null
  try {
    const value = JSON.parse(sessionStore()?.getItem(key) || 'null')
    if (typeof value?.generation !== 'string'
      || typeof value.episodeId !== 'string' || !value.episodeId
      || (value.requestId !== null && (typeof value.requestId !== 'string' || !value.requestId || value.requestId.length > 64))
      || !Number.isSafeInteger(value.version) || value.version < 0
      || (value.reason !== 'manual' && value.reason !== 'stuck' && value.reason !== 'disabled')) return null
    return value
  } catch {
    return null
  }
}

export function saveTeachBackExit(key: string, pointer: TeachBackExitPointer | null): boolean {
  const store = sessionStore()
  if (!key || !store) return false
  try {
    if (pointer) store.setItem(key, JSON.stringify(pointer))
    else store.removeItem(key)
    return true
  } catch {
    return false
  }
}

function listStorageKeys(store: Storage): string[] {
  const keys: string[] = []
  for (let i = 0; i < store.length; i += 1) {
    const k = store.key(i)
    if (typeof k === 'string') keys.push(k)
  }
  return keys
}

export function clearTeachBackStorageForConversation(userId: unknown, conversationId: number) {
  if (!isValidStudentStorageId(userId)) return
  const store = sessionStore()
  if (!store) return
  try {
    store.removeItem(buildTeachBackExitKey(userId, conversationId))
    const needle = `:conversation-${conversationId}:`
    const draftPrefix = `${TEACH_BACK_DRAFT_PREFIX}:${userId}:`
    for (const key of listStorageKeys(store)) {
      if (key.startsWith(draftPrefix) && key.includes(needle)) {
        store.removeItem(key)
      }
    }
    const pending = readTeachBackPending(userId)
    if (pending && pending.conversationId === conversationId) {
      store.removeItem(buildTeachBackPendingKey(userId))
    }
  } catch {
    // Restricted WebView.
  }
}

export function clearAllTeachBackStorage() {
  for (const store of [sessionStore(), (() => {
    try {
      return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined' ? window.localStorage : null
    } catch {
      return null
    }
  })()]) {
    if (!store) continue
    try {
      for (const key of listStorageKeys(store)) {
        if (key.startsWith(TEACH_BACK_DRAFT_PREFIX) || key.startsWith(TEACH_BACK_PENDING_PREFIX) || key.startsWith(TEACH_BACK_EXIT_PREFIX)) {
          store.removeItem(key)
        }
      }
    } catch {
      // Restricted WebView.
    }
  }
}

export function isStandaloneHelpPhrase(input: string): boolean {
  const normalized = input.trim().replace(/[。！!？?，,、\s]+$/g, '')
  if (!normalized || normalized.length > 16) return false
  return STANDALONE_HELP_PHRASES.has(normalized)
}

export function isExplicitNewTopicIntent(input: string): boolean {
  const trimmed = input.trim()
  if (!trimmed || REPHRASE_EXEMPT_PATTERN.test(trimmed)) return false
  return NEW_TOPIC_PATTERNS.some((pattern) => pattern.test(trimmed))
}

export function canStartTeachBackAtMessage(params: {
  role?: string | null
  subject: string
  conversationId: number | null
  archived: boolean
  resolved: boolean
  hasIntegrationContext: boolean
  teachBack: TeachBackSummary | null
  teachBackUnsupported: boolean
  sending: boolean
  teachBackSending: boolean
  hasStoppedQuestion: boolean
  messages: ReadonlyArray<ChatMessageRead>
  messageIndex: number
}): boolean {
  const {
    role,
    subject,
    conversationId,
    archived,
    resolved,
    hasIntegrationContext,
    teachBack,
    teachBackUnsupported,
    sending,
    teachBackSending,
    hasStoppedQuestion,
    messages,
    messageIndex,
  } = params

  if (role !== 'student' || subject !== '物理' || !conversationId) return false
  if (archived || resolved || hasIntegrationContext || teachBackUnsupported) return false
  if (!teachBack || !teachBack.available || teachBack.mode !== 'ordinary' || teachBack.pending) return false
  if (!Array.isArray(teachBack.allowed_targets) || teachBack.allowed_targets.length === 0) return false
  if (sending || teachBackSending || hasStoppedQuestion) return false
  if (messageIndex !== messages.length - 1) return false

  const message = messages[messageIndex]
  if (!message || message.role !== 'assistant' || !message.id) return false
  if (message.error || (message.delivery_status && message.delivery_status !== 'completed')) return false
  return teachBack.latest_anchor_message_id === message.id
}

export function isModelAllowedForTeachBack(
  teachBack: TeachBackSummary | null,
  model?: ChatModelOption | null,
): { allowed: boolean; reason: string } {
  if (!model?.key) {
    return { allowed: false, reason: '当前模型暂不可用，讲解稿已保留。' }
  }
  const allowedKeys = teachBack?.allowed_model_keys
  if (Array.isArray(allowedKeys)) {
    if (allowedKeys.length === 0) {
      return { allowed: false, reason: '当前暂无开放反向讲解的模型，讲解稿已保留。' }
    }
    if (!allowedKeys.includes(model.key)) {
      return { allowed: false, reason: `当前所选模型（${model.name}）暂未开放反向讲解，讲解稿已保留，可切换支持模型后再发。` }
    }
  }
  return { allowed: true, reason: '' }
}

export function groupTeachBackEpisodesForAnchor(
  teachBack: TeachBackSummary | null,
  anchorMessageId: number | undefined,
): TeachBackEpisodeGroup[] {
  if (!teachBack || !anchorMessageId) return []
  const byEpisode = new Map<string, TeachBackEpisodeGroup>()

  for (const turn of teachBack.turns || []) {
    if (turn.anchor_message_id !== anchorMessageId) continue
    let group = byEpisode.get(turn.episode_id)
    if (!group) {
      group = {
        episodeId: turn.episode_id,
        anchorMessageId: turn.anchor_message_id,
        target: turn.target,
        turns: [],
        isActive: false,
        hasUnsettled: false,
      }
      byEpisode.set(turn.episode_id, group)
    }
    if (!group.turns.some((existing) => existing.request_id === turn.request_id)) {
      group.turns.push(turn)
    }
    if (turn.status === 'unsettled') {
      group.hasUnsettled = true
    }
  }

  const isCurrentAnchorActive = (
    teachBack.mode !== 'ordinary'
    && Boolean(teachBack.episode_id)
    && teachBack.anchor_message_id === anchorMessageId
  )
  if (isCurrentAnchorActive && teachBack.episode_id) {
    let activeGroup = byEpisode.get(teachBack.episode_id)
    if (!activeGroup) {
      activeGroup = {
        episodeId: teachBack.episode_id,
        anchorMessageId,
        target: teachBack.target || 'reason',
        turns: [],
        isActive: true,
        hasUnsettled: false,
      }
      byEpisode.set(teachBack.episode_id, activeGroup)
    } else {
      activeGroup.isActive = true
    }
  }

  return Array.from(byEpisode.values())
}

export function isStaleTeachBackEvent(params: {
  expectedConversationId: number
  expectedEpisodeId: string
  expectedRequestId: string
  currentVersion: number
  data: Record<string, unknown>
}): boolean {
  const { expectedConversationId, expectedEpisodeId, expectedRequestId, currentVersion, data } = params
  if (typeof data.conversation_id === 'number' && data.conversation_id !== expectedConversationId) return true
  if (typeof data.episode_id === 'string' && data.episode_id && data.episode_id !== expectedEpisodeId) return true
  if (typeof data.request_id === 'string' && data.request_id && data.request_id !== expectedRequestId) return true
  if (typeof data.version === 'number' && data.version < currentVersion) return true
  return false
}

export function buildStuckCarryOverText(target: TeachBackTarget | null, lastUtterance: string): string {
  const cleaned = lastUtterance.trim()
  const label = teachBackTargetLabel(target)
  if (!cleaned) return `我刚才在讲「${label}」时卡住了，请继续引导我。`
  return `我刚才在讲「${label}」时说到：“${cleaned}”，这里我还没讲明白，请继续引导我。`
}

export function appendCarryOverToDraft(currentDraft: string, carryOver: string): string {
  const trimmedDraft = currentDraft.trim()
  if (!trimmedDraft) return carryOver
  return `${currentDraft.replace(/\s+$/, '')}\n${carryOver}`
}

export function excerptText(text: string | null | undefined, maxLength = 72): string {
  const normalized = (text || '').replace(/\s+/g, ' ').trim()
  if (!normalized) return ''
  if (normalized.length <= maxLength) return normalized
  return `${normalized.slice(0, maxLength)}…`
}

export function normalizeTeachBackMode(value: unknown, fallback: TeachBackMode = 'ordinary'): TeachBackMode {
  if (value === 'ordinary' || value === 'listening' || value === 'checking' || value === 'waiting') {
    return value
  }
  return fallback
}
