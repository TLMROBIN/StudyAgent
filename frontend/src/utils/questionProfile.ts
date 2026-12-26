export const DEFAULT_PILOT_SUBJECTS = ['物理', '语文'] as const

export interface QuestionInputOrigin {
  kind: 'assistant_option'
  source_assistant_message_id: number
  option_index: number
}

export type QuestionProfileSummaryStatus = 'disabled' | 'no_evidence' | 'collecting' | 'ready'

export type EvidenceCorrectionCode =
  | 'from_teacher_or_template'
  | 'from_assistant_option'
  | 'wrong_image_or_question'
  | 'solved_on_paper'

export interface QuestionProfilePreferences {
  record_enabled: boolean
  teacher_share_enabled: boolean
  history_enabled: boolean
  global_enabled?: boolean
  global_mode?: string
  pilot_eligible?: boolean
  pilot_subjects?: string[]
  can_enable_record?: boolean
  generation: number
  revision: number
  etag?: string | null
  record_since?: string | null
  share_since?: string | null
  share_classroom_id?: number | null
  notice_version?: string | null
  updated_at?: string | null
}

export interface QuestionProfilePreferencesUpdatePayload {
  record_enabled: boolean
  teacher_share_enabled?: false
  history_enabled?: false
  notice_version?: string
}

export interface QuestionProfileObservation {
  id?: string
  dimension?: string
  text: string
  source_count?: number
  supporting_tasks?: number
  known_tasks?: number
  after_hint?: boolean
  context_label?: string | null
  evidence_ids?: number[]
}

export interface QuestionProfileSummary {
  subject: string
  status: QuestionProfileSummaryStatus
  window_days: number
  distinct_tasks: number
  known_tasks: number
  observations: QuestionProfileObservation[]
  coverage_truncated?: boolean
  partial_generation_notice?: boolean
  abstain_notice?: string | null
  updated_at?: string | null
}

export interface QuestionProfileEvidenceItem {
  id: number
  subject?: string
  occurred_at: string
  task_label: string
  actions: string[]
  question_summary?: string | null
  basis_summary?: string | null
  after_hint_summary?: string | null
  source_status: string
  support_dependency?: string | null
  uptake_status: string
  state?: string
  abstain_reason?: string | null
  correction_code?: EvidenceCorrectionCode | string | null
  corrected_at?: string | null
  can_undo_correction?: boolean
  revision: number
  etag?: string | null
  conversation_id: number | null
  user_message_id: number | null
}

export interface QuestionProfileEvidencePage {
  items: QuestionProfileEvidenceItem[]
  next_cursor?: string | null
  has_more?: boolean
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
    code: 'from_teacher_or_template',
    label: '这句话来自老师或课堂模板',
    hint: '更正后会把这一项从自主表达和近期总结中剔除。',
  },
  {
    code: 'from_assistant_option',
    label: '这句话来自推荐追问',
    hint: '更正后仅记为推荐选项来源，不计为自主提问。',
  },
  {
    code: 'wrong_image_or_question',
    label: '你认错了图或题目',
    hint: '更正后会撤销有争议的题干归属并重新计算总结。',
  },
  {
    code: 'solved_on_paper',
    label: '我在纸上做过',
    hint: '仅标记为你的自述，可在对话中补充过程，不会自动计为独立迁移。',
  },
] as const

const ACTION_LABELS: Record<string, string> = {
  locate_fact: '澄清概念',
  verify: '核验思路',
  compare: '对照方法',
  explain: '追问原因',
  interpret_evaluate: '解读评价',
  procedure: '寻找起点',
  condition_change: '改变条件',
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
  unknown: '来源未知',
}

const UPTAKE_STATUS_LABELS: Record<string, string> = {
  apply: '得到提示后尝试应用',
  extend_or_correct: '得到提示后补充或修正',
  repeat: '复述了提示内容',
  acknowledge_only: '仅确认收到（不代表已理解）',
  unknown: '暂未观察到后续利用',
}

const SUPPORT_DEPENDENCY_LABELS: Record<string, string> = {
  none_visible: '提示前已表述',
  after_hint: '在提示之后',
  unknown: '提示关系未知',
}

const ABSTAIN_REASON_LABELS: Record<string, string> = {
  ambiguous_reference: '指代存在多种可能，暂未归类，不计入近期总结。',
  unclear_image: '题图不够清楚，无法核实锚点，暂未纳入近期总结。',
  ocr_low_confidence: '图片文字识别不确定，未作为你的推理依据。',
  insufficient_evidence: '本轮可核对依据不足，相关字段已留空。',
  shared_or_unknown_origin: '来源无法确认，未计入自主表达。',
  incomplete_turn: '本轮对话未完整结束，暂未纳入近期总结。',
}

const CORRECTION_CODE_LABELS: Record<string, string> = {
  from_teacher_or_template: '已更正：这句话来自老师或课堂模板',
  from_assistant_option: '已更正：这句话来自推荐追问',
  wrong_image_or_question: '已更正：题图或题目识别有误',
  solved_on_paper: '已标记自述：你在纸上做过（不升为独立迁移）',
}

export function isValidQuestionInputOrigin(origin: unknown): origin is QuestionInputOrigin {
  if (!origin || typeof origin !== 'object') return false
  const candidate = origin as Partial<QuestionInputOrigin>
  return candidate.kind === 'assistant_option'
    && typeof candidate.source_assistant_message_id === 'number'
    && Number.isInteger(candidate.source_assistant_message_id)
    && candidate.source_assistant_message_id > 0
    && typeof candidate.option_index === 'number'
    && Number.isInteger(candidate.option_index)
    && candidate.option_index >= 0
}

export function resolveRevisionTag(etag?: string | null, revision?: number | null): string {
  const normalized = typeof etag === 'string' ? etag.trim() : ''
  if (normalized) return normalized
  if (typeof revision === 'number' && Number.isInteger(revision) && revision >= 0) {
    return String(revision)
  }
  return ''
}

export function resolvePilotSubjects(preferences: QuestionProfilePreferences | null): string[] {
  const list = preferences?.pilot_subjects?.filter((item) => typeof item === 'string' && item.trim())
  return list && list.length ? list : [...DEFAULT_PILOT_SUBJECTS]
}

export function isGlobalProfileEnabled(preferences: QuestionProfilePreferences | null): boolean {
  if (!preferences) return false
  if (preferences.global_enabled === false) return false
  if (preferences.global_mode === 'off') return false
  return true
}

export function canStudentEnableRecording(preferences: QuestionProfilePreferences | null): boolean {
  if (!preferences) return false
  if (typeof preferences.can_enable_record === 'boolean') return preferences.can_enable_record
  return isGlobalProfileEnabled(preferences) && preferences.pilot_eligible !== false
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

export function formatSupportDependency(dep?: string | null): string {
  if (!dep) return ''
  return SUPPORT_DEPENDENCY_LABELS[dep.trim()] || ''
}

export function formatAbstainReason(reason?: string | null): string {
  if (!reason) return '本轮可核对依据不足，已留空且不计入近期总结。'
  return ABSTAIN_REASON_LABELS[reason.trim()] || `已留空（${reason.trim()}），不计入近期总结。`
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
