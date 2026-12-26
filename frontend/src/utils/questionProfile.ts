export const DEFAULT_PILOT_SUBJECTS = ['物理', '语文'] as const
export const QUESTION_PROFILE_NOTICE_VERSION = 'question-profile-p1' as const

export interface QuestionInputOrigin {
  assistant_message_id: number
  option_index: number
}

export type QuestionProfileSummaryStatus = 'disabled' | 'no_evidence' | 'collecting' | 'ready'

export type EvidenceCorrectionCode = 'wrong_source' | 'wrong_action' | 'wrong_context'

export interface QuestionProfilePreferences {
  record_enabled: boolean
  teacher_share_enabled: boolean
  history_enabled: boolean
  pilot_available: boolean
  available_subjects: string[]
  share_scope: string[]
  generation: number
  revision: number
  etag?: string | null
  notice_version: string
  updated_at: string | null
}

export interface QuestionProfilePreferencesUpdatePayload {
  record_enabled: boolean
  teacher_share_enabled?: false
  history_enabled?: false
  notice_version?: typeof QUESTION_PROFILE_NOTICE_VERSION
}

export interface QuestionProfileComparisonWindow {
  known_tasks: number
  supporting_tasks: number
}

export interface QuestionProfileObservation {
  action: string
  description: string
  source_count: number
  supporting_tasks: number
  after_hint: boolean | null
  evidence_ids: number[]
  comparison?: {
    previous: QuestionProfileComparisonWindow
    recent: QuestionProfileComparisonWindow
  }
}

export interface QuestionProfileSummary {
  status: QuestionProfileSummaryStatus
  window_days: number
  distinct_tasks: number
  known_tasks: number
  observations: QuestionProfileObservation[]
  coverage_truncated: boolean
  records_may_be_incomplete: boolean
  updated_at: string | null
}

export interface QuestionProfileEvidenceItem {
  id: number
  occurred_at: string
  task_label: string
  actions: string[]
  source_status: string
  uptake_status: string
  revision: number
  etag?: string | null
  correction_code: EvidenceCorrectionCode | null
  conversation_id: number | null
  user_message_id: number | null
}

export interface QuestionProfileEvidencePage {
  items: QuestionProfileEvidenceItem[]
  next_cursor: string | null
}

export type QuestionProfileCorrectionPayload =
  | { action: 'correct'; reason_code: EvidenceCorrectionCode }
  | { action: 'undo_correction' }

export interface CorrectionOption {
  code: EvidenceCorrectionCode
  label: string
  hint: string
}

export const QUESTION_PROFILE_CORRECTION_OPTIONS: readonly CorrectionOption[] = [
  {
    code: 'wrong_source',
    label: '来源判断不准确',
    hint: '例如这句话来自老师、课堂模板或推荐追问；更正后会从自主来源与近期总结中剔除。',
  },
  {
    code: 'wrong_action',
    label: '提问动作归类不准确',
    hint: '系统对本轮提问动作的识别与实际不符；更正后会清空争议动作并重新计算总结。',
  },
  {
    code: 'wrong_context',
    label: '题目或上下文归属有误',
    hint: '例如认错了题图、题目或跨题关联；更正后会撤销本题归属并重新计算总结。',
  },
] as const

const ACTION_LABELS: Record<string, string> = {
  locate_fact: '澄清概念或事实',
  verify: '核验判断',
  compare: '对照方法或说法',
  explain: '追问原因或依据',
  interpret_evaluate: '解读或评价',
  procedure: '寻找解法入口',
  condition_change: '改变条件看变化',
  coordination: '交流确认',
  unclear: '待澄清',
}

const SOURCE_STATUS_LABELS: Record<string, string> = {
  self_explicit: '可核对自主表达',
  student_typed_source_unknown: '学生输入（来源待确认）',
  assistant_option: '来自推荐追问',
  teacher_template: '来自老师或课堂模板',
  task_text: '题干已有内容',
  mixed: '混合来源',
  student_disputed: '已标记来源存疑',
  unknown: '来源未知',
}

const UPTAKE_STATUS_LABELS: Record<string, string> = {
  apply: '得到提示后尝试应用（非独立理解）',
  extend_or_correct: '得到提示后补充或修正（非独立理解）',
  repeat: '复述了提示内容',
  acknowledge_only: '仅确认收到（不代表已理解）',
  unknown: '暂未观察到后续利用',
}

const CORRECTION_CODE_LABELS: Record<string, string> = {
  wrong_source: '已更正：来源判断不准确（已从近期总结剔除）',
  wrong_action: '已更正：提问动作归类不准确（已从近期总结剔除）',
  wrong_context: '已更正：题目或上下文归属有误（已从近期总结剔除）',
}

export function isValidQuestionInputOrigin(origin: unknown): origin is QuestionInputOrigin {
  if (!origin || typeof origin !== 'object' || Array.isArray(origin)) return false
  const record = origin as Record<string, unknown>
  const keys = Object.keys(record)
  if (keys.length !== 2 || !keys.includes('assistant_message_id') || !keys.includes('option_index')) {
    return false
  }
  const assistantMessageId = record.assistant_message_id
  const optionIndex = record.option_index
  return typeof assistantMessageId === 'number'
    && Number.isSafeInteger(assistantMessageId)
    && assistantMessageId > 0
    && typeof optionIndex === 'number'
    && Number.isInteger(optionIndex)
    && optionIndex >= 0
    && optionIndex <= 31
}

export function serializeQuestionInputOrigin(origin: QuestionInputOrigin): string {
  return JSON.stringify({
    assistant_message_id: origin.assistant_message_id,
    option_index: origin.option_index,
  })
}

export function resolveRevisionTag(etag?: string | null, revision?: number | null): string {
  const normalized = typeof etag === 'string' ? etag.trim() : ''
  if (normalized) return normalized
  if (typeof revision === 'number' && Number.isInteger(revision) && revision >= 0) {
    return `"${revision}"`
  }
  return ''
}

export function resolveAvailableSubjects(preferences: QuestionProfilePreferences | null): string[] {
  const list = preferences?.available_subjects?.filter((item) => typeof item === 'string' && item.trim())
  return list && list.length ? list : []
}

export function isPilotAvailable(preferences: QuestionProfilePreferences | null): boolean {
  return Boolean(preferences?.pilot_available)
}

export function canStudentEnableRecording(preferences: QuestionProfilePreferences | null): boolean {
  return Boolean(preferences?.pilot_available && resolveAvailableSubjects(preferences).length > 0)
}

export function shouldShowQuestionProfileCard(preferences: QuestionProfilePreferences | null): boolean {
  if (!preferences) return false
  return preferences.pilot_available || preferences.record_enabled || preferences.generation > 0
}

export function formatActionLabel(action: string): string {
  const key = action.trim()
  return ACTION_LABELS[key] || key
}

export function formatSourceStatus(status: string): string {
  const key = status.trim()
  return SOURCE_STATUS_LABELS[key] || '来源待确认'
}

export function formatUptakeStatus(status: string): string {
  const key = status.trim()
  return UPTAKE_STATUS_LABELS[key] || '暂未观察到后续利用'
}

export function formatCorrectionBadge(code?: string | null): string {
  if (!code) return ''
  return CORRECTION_CODE_LABELS[code.trim()] || '已记录你的更正'
}

export function formatCampusTime(iso?: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date)
}

export function parsePositiveIntQuery(value: unknown): number | null {
  const raw = Array.isArray(value) ? value[0] : value
  if (typeof raw !== 'string' || !/^\d+$/.test(raw.trim())) return null
  const num = Number(raw.trim())
  return Number.isSafeInteger(num) && num > 0 ? num : null
}

// Memory-only return state for restoring growth page scroll/subject after jumping to a chat message.
// Never writes profile data to localStorage/sessionStorage.
interface GrowthReturnState {
  ownerId: number
  scrollY: number
  subject: string
  expandedEvidenceId: number | null
}

let pendingGrowthReturn: GrowthReturnState | null = null

export function saveGrowthReturnState(state: GrowthReturnState) {
  pendingGrowthReturn = { ...state }
}

export function consumeGrowthReturnState(ownerId: number | null | undefined): GrowthReturnState | null {
  if (!pendingGrowthReturn || typeof ownerId !== 'number' || pendingGrowthReturn.ownerId !== ownerId) {
    pendingGrowthReturn = null
    return null
  }
  const snapshot = pendingGrowthReturn
  pendingGrowthReturn = null
  return snapshot
}

export function clearGrowthReturnState() {
  pendingGrowthReturn = null
}
