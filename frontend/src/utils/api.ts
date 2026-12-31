import axios from 'axios'

import {
  getStoredAccessToken,
  getStoredRefreshToken,
  CAMPUS_REOPEN,
  isCampusSessionInvalidated,
  notifySessionExpired,
  storeAuthTokens,
  generation,
  requireGeneration,
} from './authSession'
import { HISTORY_OPEN_TRACE_HEADER, activeHistoryOpenTrace, historyOpenTraceForUrl, type HistoryOpenTrace } from './historyOpenTrace'
import {
  isValidQuestionInputOrigin,
  normalizeFeedbackRating,
  normalizeObservationUnit,
  resolveRevisionTag,
  sanitizeAdminQuestionProfileSummary,
  serializeQuestionInputOrigin,
  type AdminQuestionProfileObservation,
  type AdminQuestionProfileSummary,
  type QuestionInputOrigin,
  type QuestionProfileCorrectionPayload,
  type QuestionProfileEvidenceItem,
  type QuestionProfileEvidencePage,
  type QuestionProfileFeedbackPayload,
  type QuestionProfileFeedbackRating,
  type QuestionProfileFeedbackResult,
  type QuestionProfilePreferences,
  type QuestionProfilePreferencesUpdatePayload,
  type QuestionProfileSummary,
} from './questionProfile'

export type {
  AdminQuestionProfileObservation,
  AdminQuestionProfileSummary,
  QuestionInputOrigin,
  QuestionProfileCorrectionPayload,
  QuestionProfileEvidenceItem,
  QuestionProfileEvidencePage,
  QuestionProfileFeedbackPayload,
  QuestionProfileFeedbackRating,
  QuestionProfileFeedbackResult,
  QuestionProfilePreferences,
  QuestionProfilePreferencesUpdatePayload,
  QuestionProfileSummary,
} from './questionProfile'

declare module 'axios' {
  interface AxiosRequestConfig<D = any> {
    _retryAuthRefresh?: boolean
    _generation?: string
    _historyOpenTrace?: HistoryOpenTrace
    skipAuthRedirect?: boolean
  }

  interface InternalAxiosRequestConfig<D = any> {
    _retryAuthRefresh?: boolean
    _generation?: string
    skipAuthRedirect?: boolean
  }
}

export interface StreamEvent {
  event: string
  data: Record<string, unknown>
}

export interface StreamChatOptions {
  signal?: AbortSignal
  retryAttempts?: number
  retryDelayMs?: number
  resumeRequestId?: string
}

export interface KnowledgeAsset {
  asset_id: string
  filename: string
  content_type: string
  url: string
  title?: string | null
  description?: string | null
}

export interface ChatMessageAttachment {
  attachment_id: string
  filename: string
  content_type: string
  url: string
  size_bytes?: number | null
  width?: number | null
  height?: number | null
}

export interface ChatMessageRead {
  hint_id?: string
  physics_resources?: boolean
  id?: number
  role: 'user' | 'assistant'
  content: string
  delivery_status?: 'pending' | 'completed' | 'failed' | 'cancelled' | 'blocked' | 'unsettled'
  failure_reason?: string | null
  attachment?: ChatMessageAttachment | null
  assets?: KnowledgeAsset[]
  suggested_replies?: string[]
  agent_role_snapshot?: AgentRoleSnapshot | null
  reasoning_progress?: string
  reasoning_elapsed?: number
  reasoning_finished?: boolean
  learning_summary?: string
  deep_reasoning?: boolean
  error?: string
  /** 前端本地标记：AI 已入列但还没有任何回复内容（加载动画期间） */
  pending_reply?: boolean
}

export type AgentRoleKind = 'general' | 'historical' | 'anime_original' | 'anime' | 'teacher_sim'
export type AgentRolePraiseMode = 'warm_process' | 'balanced' | 'sparse_sharp'
export type AgentRoleMoment = 'stuck' | 'partial_win' | 'misconception' | 'answer_seeking' | 'aha_moment'
export type AgentRoleStyleKey =
  | 'warm_partner_v2'
  | 'stoic_sharp_v2'
  | 'feynman_inspired_v2'
  | 'blazing_senpai_v2'

export const TEACHER_ROLE_DISCLOSURE = 'AI 风格模拟 · 非老师本人回复'

export interface TeacherRoleMeta {
  teacher_user_id?: number | null
  target_classroom_ids: number[]
  consent_confirmed: boolean
  consent_note?: string | null
}

export interface AgentRoleStyleConfig {
  style_key?: AgentRoleStyleKey | null
  tone: string
  explanation_pace: string
  analogy_style: string
  formality: string
  sentence_length: string
  traits: string[]
  kind?: AgentRoleKind | null
  tags?: string[] | null
  sample_utterance?: string | null
  disclosure?: string | null
  persona_voice?: string | null
  knowledge_lens?: string | null
  catchphrases?: string[] | null
  rolex_moments?: Partial<Record<AgentRoleMoment, string>> | null
  praise_mode?: AgentRolePraiseMode | null
  forbidden_habits?: string | null
  teacher_meta?: TeacherRoleMeta | null
}

export interface AgentRoleSnapshot {
  role_id: number | null
  name: string | null
  display_name: string | null
  emoji?: string | null
  kind?: AgentRoleKind | null
  disclosure?: string | null
  revision_id: number | null
  revision: number | null
  content_hash: string | null
  applied?: boolean
  rewritten?: boolean
}

export function normalizeAgentRoleSnapshot(raw: unknown): AgentRoleSnapshot | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const record = raw as Record<string, unknown>
  const roleId = typeof record.role_id === 'number' && Number.isSafeInteger(record.role_id) && record.role_id > 0
    ? record.role_id
    : null
  const revisionId = typeof record.revision_id === 'number' && Number.isSafeInteger(record.revision_id) && record.revision_id > 0
    ? record.revision_id
    : null
  const revision = typeof record.revision === 'number' && Number.isSafeInteger(record.revision) && record.revision > 0
    ? record.revision
    : null
  const rewritten = record.rewritten === true
  const applied = typeof record.applied === 'boolean'
    ? record.applied
    : Boolean(roleId && !rewritten)
  const displayName = typeof record.display_name === 'string' && record.display_name.trim()
    ? record.display_name.trim()
    : (rewritten ? '导师' : null)
  if (!applied && !rewritten) return null
  return {
    role_id: applied ? roleId : null,
    name: applied && typeof record.name === 'string' ? record.name : null,
    display_name: displayName,
    emoji: applied && typeof record.emoji === 'string' && record.emoji.trim() ? record.emoji.trim() : null,
    kind: applied && typeof record.kind === 'string' ? (record.kind as AgentRoleKind) : null,
    disclosure: applied && typeof record.disclosure === 'string' && record.disclosure.trim() ? record.disclosure.trim() : null,
    revision_id: applied ? revisionId : null,
    revision: applied ? revision : null,
    content_hash: applied && typeof record.content_hash === 'string' ? record.content_hash : null,
    applied,
    rewritten,
  }
}

export function isRoleSnapshotApplied(snapshot: AgentRoleSnapshot | null | undefined): boolean {
  if (!snapshot || snapshot.rewritten === true) return false
  if (typeof snapshot.applied === 'boolean') return snapshot.applied
  return typeof snapshot.role_id === 'number' && snapshot.role_id > 0 && Boolean(snapshot.display_name)
}

export interface AgentRolePublic {
  id: number
  name: string
  display_name: string
  emoji?: string | null
  description: string
  subjects?: string[] | null
  kind?: AgentRoleKind | null
  tags?: string[] | null
  sample_utterance?: string | null
  disclosure?: string | null
}

export interface AgentRoleRevision {
  id: number
  revision: number
  style_config: AgentRoleStyleConfig
  renderer_version: string
  content_hash: string
  created_at: string
}

export interface AgentRoleAdmin extends AgentRolePublic {
  current_revision_id: number
  is_enabled: boolean
  sort_order: number
  current_revision: AgentRoleRevision
  created_at: string
  updated_at: string
}

export interface AgentRoleDefaultTemplate {
  name: string
  display_name: string
  emoji?: string | null
  description: string
  subjects?: string[] | null
  sort_order: number
  style_config: AgentRoleStyleConfig
}

export interface AgentRolePilotClassroom {
  id: number
  grade: number
  name: string
}

export interface AgentRolePilotRevision extends AgentRolePublic {
  revision_id: number
  revision: number
  renderer_version: string
}

export interface AgentRolePilotRead {
  enabled: boolean
  subjects: string[]
  scope: 'all' | 'classrooms'
  classroom_ids: number[]
  approved_revision_ids: number[]
  allow_teacher_roles: boolean
  revision: number
  classrooms: AgentRolePilotClassroom[]
  enabled_revisions: AgentRolePilotRevision[]
}

export interface AgentRolePilotUpdatePayload {
  enabled: boolean
  subjects: string[]
  scope: 'all' | 'classrooms'
  classroom_ids: number[]
  approved_revision_ids: number[]
  allow_teacher_roles: boolean
  expected_revision: number
}

export interface AgentRoleTeacherInterviewPayload {
  name: string
  display_name: string
  emoji?: string
  subjects?: string[]
  teacher_user_id?: number | null
  target_classroom_ids?: number[]
  opening_catchphrases: string[]
  praise_phrases: string[]
  correction_phrases: string[]
  board_workflow: string
  forbidden_expressions?: string | null
  consent_confirmed?: boolean
  save_as_draft?: boolean
}

export interface AgentRoleTeacherDistillRead {
  compiled_style_config: AgentRoleStyleConfig
  rendered_prompt: string
  rendered_chars: number
  previews: Partial<Record<AgentRoleMoment, string>> & {
    stuck: string
    misconception: string
    partial_win: string
  }
  draft: AgentRoleAdmin | null
}

export type ChatRetryRoleStatus = 'available' | 'unavailable' | 'none'

export interface ChatRetryCheckResponse {
  user_message_id: number
  original_role_id: number | null
  original_role_display_name: string | null
  role_retry_status: ChatRetryRoleStatus
}

export type TeachBackTarget = 'reason' | 'relation' | 'diagram'
export type TeachBackMode = 'ordinary' | 'listening' | 'checking' | 'waiting'

export interface TeachBackTurn {
  request_id: string
  episode_id: string
  anchor_message_id: number
  target: TeachBackTarget
  message: string
  content: string
  status: 'completed' | 'unsettled'
  explained?: boolean
}

export interface TeachBackSummary {
  conversation_id: number
  available: boolean
  version: number
  mode: TeachBackMode
  allowed_targets: TeachBackTarget[]
  latest_anchor_message_id: number | null
  allowed_model_keys: string[]
  episode_id: string | null
  anchor_message_id: number | null
  task_start_message_id: number | null
  task_image_message_id?: number | null
  target: TeachBackTarget | null
  pending: boolean
  pending_request_id: string | null
  pending_status?: 'running' | 'unsettled' | null
  turns: TeachBackTurn[]
}

export type TeachBackControlRequest =
  | {
      action: 'start'
      expected_version: number
      anchor_message_id: number
      target: TeachBackTarget
    }
  | {
      action: 'exit'
      expected_version: number
      episode_id: string
      reason?: string
    }

export interface TeachBackStreamRequest {
  episode_id: string
  expected_version: number
  request_id: string
  message: string
  llm_model: string
  explicit_model: boolean
  deep_reasoning: boolean
  retry_of?: string
}

export interface TeachBackRetryCheckRequest {
  kind: 'teach_back'
  conversation_id: number
  episode_id: string
  expected_version: number
  message: string
  llm_model?: string
  explicit_model?: boolean
  deep_reasoning?: boolean
}

export interface TeachBackRetryCheckResponse {
  retry_allowed?: boolean
  can_retry?: boolean
  current_version?: number
  version?: number
  reason?: string | null
}

export interface ChatConversationRead {
  has_integration_context?: boolean
  id: number
  subject: string
  topic: string
  guidance_stage: string
  resolved: boolean
  duration_seconds: number
  created_at: string
  is_archived: boolean
  is_pinned: boolean
  last_message_at?: string | null
  messages: ChatMessageRead[]
  incentive?: IncentiveGrant | null
  teach_back?: TeachBackSummary | null
}

export interface StreamChatRequest {
  contextETag?: string
  subject: string
  message?: string
  conversation_id?: number | null
  edit_message_id?: number | null
  request_id?: string | null
  retry_of?: string | null
  retry_image_message_id?: number
  llm_model?: string | null
  explicit_model?: boolean
  deep_reasoning?: boolean
  role_id?: number | null
  retry_without_role?: boolean
  image?: File | null
  question_input_origin?: QuestionInputOrigin | null
}

export interface ChatModelOption {
  key: string
  name: string
  description: string
  supports_deep_reasoning?: boolean
  reasoning_defaults_to_low?: boolean
  billing_mode?: 'request_count' | 'token_usage' | 'free_local'
  quota?: ChatModelQuota
}

export interface ChatModelQuota {
  daily_request_limit?: number | null
  remaining_requests?: number | null
  daily_token_limit?: number | null
  remaining_tokens?: number | null
  quota_exhausted: boolean
  message: string
}

export interface ChatModelStatus {
  key: string
  status: 'available' | 'unavailable' | 'unknown'
  explicit_status?: ChatModelStatus['status']
  message: string
}

export interface ChatSubjectOption {
  name: string
  knowledge_base_available: boolean
  question_bank_available: boolean
}

export interface LLMProviderAccount {
  id: number
  provider_name: string
  display_name: string
  base_url: string
  account_billing_type: 'token_plan' | 'pay_as_you_go' | 'local'
  is_enabled: boolean
  has_api_key: boolean
  created_at: string
}

export interface LLMProviderAccountPayload {
  provider_name: string
  display_name: string
  base_url: string
  api_key?: string
  account_billing_type: 'token_plan' | 'pay_as_you_go' | 'local'
  is_enabled?: boolean
}

export interface LLMQuotaPolicyPayload {
  billing_mode: 'request_count' | 'token_usage' | 'free_local'
  user_daily_request_limit?: number | null
  user_daily_token_limit?: number | null
  school_daily_request_limit?: number | null
  school_daily_token_limit?: number | null
  provider_rolling_5h_request_limit?: number | null
  provider_weekly_request_limit?: number | null
  max_completion_tokens?: number | null
  count_cache_hit?: boolean
  fail_closed_on_store_error?: boolean
}

export interface LLMQuotaPolicy extends LLMQuotaPolicyPayload {
  id: number
  count_cache_hit: boolean
  fail_closed_on_store_error: boolean
}

export interface LLMModelConfigPayload {
  model_key: string
  display_name: string
  description?: string
  provider_account_id: number
  provider_model: string
  capability_text?: boolean
  capability_vision?: boolean
  vision_understanding_priority?: boolean
  is_enabled?: boolean
  is_primary?: boolean
  is_fallback?: boolean
  sort_order?: number
  quota_policy: LLMQuotaPolicyPayload
}

export interface LLMModelConfig {
  id: number
  model_key: string
  display_name: string
  description: string
  provider_account_id: number
  provider_model: string
  capability_text: boolean
  capability_vision: boolean
  vision_understanding_priority: boolean
  is_enabled: boolean
  is_primary: boolean
  is_fallback: boolean
  sort_order: number
  quota_policy: LLMQuotaPolicy
  created_at: string
}

export interface LLMUsageSummary {
  model_key: string
  billing_mode: string
  request_count: number
  total_tokens: number
}

export interface ChatModelAssignments {
  student_keys: string[] | null
  topic_primary_key: string | null
  answer_fallback_keys: string[]
  image_keys: string[]
  topic_fallback_keys: string[]
}

export interface LLMTopicRoute {
  role: 'primary' | 'fallback'
  model_key: string
  source: 'admin' | 'settings'
  configured: boolean
}

export type LLMDeleteBlocker =
  | 'topic_primary'
  | 'default_answer'
  | 'message_history'
  | 'usage_history'

export interface LLMModelRouting {
  default_key: string
  builtin_default: boolean
  default_uses_generic?: boolean
  generic_models?: string[]
  student_keys: string[]
  direct_text_keys: string[]
  fallback_keys: string[]
  default_text_chain?: string[]
  manual_text_fallback_keys?: Record<string, string[]>
  image_keys: string[]
  image_first_keys: string[]
  direct_image_keys?: string[]
  image_preferred_keys?: string[]
  topic_keys: string[]
  topic_routes?: LLMTopicRoute[]
  delete_blockers?: Record<string, string[]>
  assignments?: Partial<ChatModelAssignments>
}

export interface LLMProbeCheck {
  status: 'passed' | 'failed' | 'untested'
  detail: string
  elapsed_ms: number | null
}

export interface LLMModelProbe {
  text: LLMProbeCheck
  vision: LLMProbeCheck
}

export type AuthorizedAssetResource = KnowledgeAsset | ChatMessageAttachment | FeedbackAttachment

export interface QuestionRecommendationRequest {
  subject: string
  recommendation_mode: 'context' | 'keyword'
  question?: string
  conversation_id?: number | null
  limit?: number
  student_grade?: number | null
  include_solutions?: boolean
  difficulty_preference?: 'basic' | 'standard' | 'advanced'
}

export interface QuestionRecommendation {
  chunk_id: number
  document_id: number
  document_filename?: string | null
  subject: string
  resource_type: string
  grade?: number | null
  chapter?: string | null
  section?: string | null
  difficulty?: string | null
  question_number?: string | null
  question_text: string
  contains_images: boolean
  image_count: number
  assets: KnowledgeAsset[]
  answer_text?: string | null
  explanation_text?: string | null
}

export interface NotificationItem {
  id: number
  title: string
  content: string
  is_archived: boolean
  created_at: string
  updated_at: string
  archived_at?: string | null
}

export interface NotificationPayload {
  title: string
  content: string
}

export interface StudentFeedbackItem {
  id: number
  content: string
  attachments: FeedbackAttachment[]
  reply_content?: string | null
  replied_by_name?: string | null
  replied_at?: string | null
  student_unread: boolean
  created_at: string
  updated_at: string
}

export interface StudentFeedbackList {
  items: StudentFeedbackItem[]
  daily_limit: number
  daily_remaining: number
  feedback_banned: boolean
  unread_reply_count: number
}

export interface AdminFeedbackItem extends StudentFeedbackItem {
  student_id: number
  student_name: string
  student_username: string
  submitter_role?: 'student' | 'teacher' | 'admin' | null
  student_grade?: number | null
  grade_label?: string | null
  classroom_name?: string | null
  classroom_label?: string | null
  student_feedback_banned: boolean
  is_archived: boolean
  archived_at?: string | null
}

export interface FeedbackPayload {
  content: string
  images?: File[]
}

export interface FeedbackAttachment {
  asset_id: string
  attachment_id: string
  filename: string
  content_type: string
  url: string
  size_bytes: number
}

export interface FeedbackReplyPayload {
  reply_content: string
}

export interface FeedbackBanPayload {
  reason?: string | null
}

export interface FeedbackBanResult {
  student_id: number
  is_banned: boolean
  reason?: string | null
  banned_at?: string | null
}

export interface FeedbackUnreadSummary {
  unread_feedback_replies: number
  unread_release_notes: number
  has_unread: boolean
}

export interface ReleaseNoteItem {
  id: number
  title: string
  content: string
  is_published: boolean
  is_read: boolean
  published_at?: string | null
  created_at: string
  updated_at: string
}

export interface ReleaseNoteList {
  items: ReleaseNoteItem[]
  unread_count: number
}

export interface ReleaseNotePayload {
  title: string
  content: string
  is_published: boolean
}

const rawBase = import.meta.env.VITE_API_BASE_URL || `${import.meta.env.BASE_URL}api`
export const apiBase = rawBase.endsWith('/') ? rawBase.slice(0, -1) : rawBase

export const api = axios.create({
  baseURL: apiBase,
})

interface TokenRefreshResponse {
  access_token: string
  refresh_token: string
}

let refreshPromise: Promise<string> | null = null

function isAuthBypassRequest(requestUrl: string): boolean {
  return requestUrl.endsWith('/auth/student/login')
    || requestUrl.endsWith('/auth/staff/login')
    || requestUrl.endsWith('/auth/refresh')
    || requestUrl.endsWith('/auth/logout')
}

async function refreshAccessToken(skipAuthRedirect = false, historyTrace?: HistoryOpenTrace): Promise<string> {
  const gen = generation()
  try {
    const refreshToken = getStoredRefreshToken()
    if (!refreshToken) throw createSessionExpiredError()

    if (!refreshPromise) {
      const url = `${apiBase}/auth/refresh`
      const trace = historyTrace && historyOpenTraceForUrl(url, historyTrace)
      refreshPromise = axios.post<TokenRefreshResponse>(
        url,
        { refresh_token: refreshToken },
        { skipAuthRedirect: true, ...(trace && { headers: { [HISTORY_OPEN_TRACE_HEADER]: trace.nextRequest() } }) },
      ).then(({ data }) => {
        requireGeneration(gen)
        storeAuthTokens(data.access_token, data.refresh_token)
        return data.access_token
      }).finally(() => {
        refreshPromise = null
      })
    }

    return await refreshPromise
  } catch (error) {
    requireGeneration(gen)
    if (axios.isAxiosError(error) && isCampusSessionInvalidated(error.response?.data)) {
      notifySessionExpired(CAMPUS_REOPEN, historyTrace?.id)
      throw createSessionExpiredError()
    }
    // A background resource can share token refresh without signing the user out.
    if (skipAuthRedirect) throw error
    notifySessionExpired(undefined, historyTrace?.id)
    throw createSessionExpiredError()
  }
}

api.interceptors.request.use((config) => {
  config._generation = generation()
  const trace = config._historyOpenTrace ?? activeHistoryOpenTrace()
  const historyTrace = trace && historyOpenTraceForUrl(api.getUri({
    baseURL: config.baseURL, url: config.url, allowAbsoluteUrls: config.allowAbsoluteUrls,
  }), trace)
  if (historyTrace) {
    config._historyOpenTrace = historyTrace
    config.headers.set(HISTORY_OPEN_TRACE_HEADER, historyTrace.nextRequest())
  }
  const token = getStoredAccessToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => {
    requireGeneration(response.config._generation || '')
    return response
  },
  async (error) => {
    if (error.config) requireGeneration(error.config._generation || '')
    if (axios.isAxiosError(error) && error.response?.status === 401) {
      const historyTrace = error.config?._historyOpenTrace
      let detail = error.response.data
      if (detail instanceof Blob && detail.size <= 8192 && detail.type.includes('json')) {
        detail = await detail.text().then(JSON.parse).catch(() => null)
        if (error.config) requireGeneration(error.config._generation || '')
      }
      if (isCampusSessionInvalidated(detail)) {
        notifySessionExpired(CAMPUS_REOPEN, historyTrace?.id)
        return Promise.reject(error)
      }
      const requestConfig = error.config
      const requestUrl = requestConfig?.url || ''
      const skipAuthRedirect = requestConfig?.skipAuthRedirect || isAuthBypassRequest(requestUrl)

      if (requestConfig && !requestConfig._retryAuthRefresh && !isAuthBypassRequest(requestUrl)) {
        try {
          const nextAccessToken = await refreshAccessToken(skipAuthRedirect, historyTrace)
          requestConfig._retryAuthRefresh = true
          requestConfig.headers = requestConfig.headers ?? {}
          requestConfig.headers.Authorization = `Bearer ${nextAccessToken}`
          return api(requestConfig)
        } catch (refreshError) {
          return Promise.reject(refreshError)
        }
      }

      if (!skipAuthRedirect) {
        notifySessionExpired(undefined, historyTrace?.id)
      }
    }
    return Promise.reject(error)
  },
)

export async function fetchQuestionRecommendations(
  payload: QuestionRecommendationRequest,
): Promise<QuestionRecommendation[]> {
  const { data } = await api.post<QuestionRecommendation[]>('/chat/recommendations', payload)
  return data
}

export async function fetchChatModels(): Promise<ChatModelOption[]> {
  const { data } = await api.get<ChatModelOption[]>('/chat/models')
  return data
}

export async function fetchChatModelStatuses(): Promise<ChatModelStatus[]> {
  const { data } = await api.get<ChatModelStatus[]>('/chat/models/status')
  return data
}

export async function fetchChatSubjects(): Promise<ChatSubjectOption[]> {
  const { data } = await api.get<ChatSubjectOption[]>('/chat/subjects')
  return data
}

export async function fetchEnabledAgentRoles(subject: string): Promise<AgentRolePublic[]> {
  const { data } = await api.get<AgentRolePublic[]>('/agent-roles/enabled', { params: { subject } })
  return data
}

export async function fetchAgentRoles(): Promise<AgentRoleAdmin[]> {
  const { data } = await api.get<AgentRoleAdmin[]>('/agent-roles/')
  return data
}

export async function fetchAgentRoleDefaults(): Promise<AgentRoleDefaultTemplate[]> {
  const { data } = await api.get<AgentRoleDefaultTemplate[]>('/agent-roles/role-defaults')
  return data
}

export async function importAgentRoleDefaults(): Promise<{ created: number; skipped: number }> {
  const { data } = await api.post<{ created: number; skipped: number }>('/agent-roles/import-defaults')
  return data
}

export async function fetchAgentRolePilot(): Promise<AgentRolePilotRead> {
  const { data } = await api.get<AgentRolePilotRead>('/agent-roles/pilot')
  return data
}

export async function updateAgentRolePilot(payload: AgentRolePilotUpdatePayload): Promise<AgentRolePilotRead> {
  const { data } = await api.put<AgentRolePilotRead>('/agent-roles/pilot', {
    enabled: Boolean(payload.enabled),
    subjects: payload.subjects,
    scope: payload.scope,
    classroom_ids: payload.classroom_ids,
    approved_revision_ids: payload.approved_revision_ids,
    allow_teacher_roles: Boolean(payload.allow_teacher_roles),
    expected_revision: payload.expected_revision,
  })
  return data
}

export async function distillTeacherAgentRole(
  payload: AgentRoleTeacherInterviewPayload,
): Promise<AgentRoleTeacherDistillRead> {
  const { data } = await api.post<AgentRoleTeacherDistillRead>('/agent-roles/distill-teacher', payload)
  return data
}

export async function retryCheckChat(
  requestId: string,
  payload: { conversation_id: number; message: string; image_message_id?: number | null },
): Promise<ChatRetryCheckResponse> {
  const { data } = await api.post<ChatRetryCheckResponse>(
    `/chat/requests/${encodeURIComponent(requestId)}/retry-check`,
    payload,
  )
  return {
    user_message_id: data.user_message_id,
    original_role_id: typeof data.original_role_id === 'number' ? data.original_role_id : null,
    original_role_display_name: typeof data.original_role_display_name === 'string' ? data.original_role_display_name : null,
    role_retry_status: data.role_retry_status === 'available' || data.role_retry_status === 'unavailable'
      ? data.role_retry_status
      : 'none',
  }
}

export async function fetchActiveNotifications(): Promise<NotificationItem[]> {
  const { data } = await api.get<NotificationItem[]>('/notifications/active')
  return data
}

export async function fetchAdminNotifications(): Promise<NotificationItem[]> {
  const { data } = await api.get<NotificationItem[]>('/admin/notifications')
  return data
}

export async function createAdminNotification(payload: NotificationPayload): Promise<NotificationItem> {
  const { data } = await api.post<NotificationItem>('/admin/notifications', payload)
  return data
}

export async function updateAdminNotification(id: number, payload: NotificationPayload): Promise<NotificationItem> {
  const { data } = await api.put<NotificationItem>(`/admin/notifications/${id}`, payload)
  return data
}

export async function archiveAdminNotification(id: number): Promise<NotificationItem> {
  const { data } = await api.post<NotificationItem>(`/admin/notifications/${id}/archive`)
  return data
}

export async function fetchMyFeedback(): Promise<StudentFeedbackList> {
  const { data } = await api.get<StudentFeedbackList>('/feedback')
  return data
}

export async function createFeedback(payload: FeedbackPayload): Promise<StudentFeedbackItem> {
  if (payload.images?.length) {
    const formData = new FormData()
    formData.append('content', payload.content)
    payload.images.forEach((image) => {
      formData.append('images', image)
    })
    const { data } = await api.post<StudentFeedbackItem>('/feedback', formData)
    return data
  }
  const { data } = await api.post<StudentFeedbackItem>('/feedback', { content: payload.content })
  return data
}

export async function fetchFeedbackUnreadSummary(): Promise<FeedbackUnreadSummary> {
  const { data } = await api.get<FeedbackUnreadSummary>('/feedback/unread-summary')
  return data
}

export async function markFeedbackRead(id: number): Promise<StudentFeedbackItem> {
  const { data } = await api.post<StudentFeedbackItem>(`/feedback/${id}/read`)
  return data
}

export async function fetchAdminFeedback(includeArchived = false): Promise<AdminFeedbackItem[]> {
  const { data } = await api.get<AdminFeedbackItem[]>('/admin/feedback', {
    params: includeArchived ? { include_archived: true } : undefined,
  })
  return data
}

export async function replyAdminFeedback(id: number, payload: FeedbackReplyPayload): Promise<AdminFeedbackItem> {
  const { data } = await api.put<AdminFeedbackItem>(`/admin/feedback/${id}/reply`, payload)
  return data
}

export async function archiveAdminFeedback(id: number): Promise<AdminFeedbackItem> {
  const { data } = await api.post<AdminFeedbackItem>(`/admin/feedback/${id}/archive`)
  return data
}

export async function restoreAdminFeedback(id: number): Promise<AdminFeedbackItem> {
  const { data } = await api.delete<AdminFeedbackItem>(`/admin/feedback/${id}/archive`)
  return data
}

export async function banStudentFeedback(studentId: number, payload: FeedbackBanPayload): Promise<FeedbackBanResult> {
  const { data } = await api.post<FeedbackBanResult>(`/admin/feedback/students/${studentId}/ban`, payload)
  return data
}

export async function unbanStudentFeedback(studentId: number): Promise<FeedbackBanResult> {
  const { data } = await api.delete<FeedbackBanResult>(`/admin/feedback/students/${studentId}/ban`)
  return data
}

export async function fetchReleaseNotes(): Promise<ReleaseNoteList> {
  const { data } = await api.get<ReleaseNoteList>('/release-notes')
  return data
}

export async function markReleaseNoteRead(id: number): Promise<ReleaseNoteItem> {
  const { data } = await api.post<ReleaseNoteItem>(`/release-notes/${id}/read`)
  return data
}

export async function fetchAdminReleaseNotes(): Promise<ReleaseNoteItem[]> {
  const { data } = await api.get<ReleaseNoteItem[]>('/admin/release-notes')
  return data
}

export async function createAdminReleaseNote(payload: ReleaseNotePayload): Promise<ReleaseNoteItem> {
  const { data } = await api.post<ReleaseNoteItem>('/admin/release-notes', payload)
  return data
}

export async function updateAdminReleaseNote(id: number, payload: ReleaseNotePayload): Promise<ReleaseNoteItem> {
  const { data } = await api.put<ReleaseNoteItem>(`/admin/release-notes/${id}`, payload)
  return data
}

export interface SystemConfigItem {
  key: string
  type: 'string' | 'int' | 'enum'
  choices?: string[] | null
  secret: boolean
  description: string
  default: string
  source: 'db' | 'env' | 'default'
  has_value: boolean
  value: string
}

export async function fetchSystemConfig(): Promise<SystemConfigItem[]> {
  const { data } = await api.get<{ items: SystemConfigItem[] }>('/admin/system-config')
  return data.items
}

export async function updateSystemConfig(payload: Record<string, string | null>): Promise<Record<string, string>> {
  const { data } = await api.put<{ changed: Record<string, string> }>('/admin/system-config', payload)
  return data.changed
}

export async function fetchLLMProviderAccounts(): Promise<LLMProviderAccount[]> {
  const { data } = await api.get<LLMProviderAccount[]>('/llm-providers/accounts')
  return data
}

export async function createLLMProviderAccount(payload: LLMProviderAccountPayload): Promise<LLMProviderAccount> {
  const { data } = await api.post<LLMProviderAccount>('/llm-providers/accounts', payload)
  return data
}

export async function updateLLMProviderAccount(id: number, payload: LLMProviderAccountPayload): Promise<LLMProviderAccount> {
  const { data } = await api.put<LLMProviderAccount>(`/llm-providers/accounts/${id}`, payload)
  return data
}

export async function deleteLLMProviderAccount(id: number): Promise<void> {
  await api.delete(`/llm-providers/accounts/${id}`)
}

export async function fetchLLMModelConfigs(): Promise<LLMModelConfig[]> {
  const { data } = await api.get<LLMModelConfig[]>('/llm-providers/models')
  return data
}

export async function fetchLLMModelRouting(): Promise<LLMModelRouting> {
  const { data } = await api.get<LLMModelRouting>('/llm-providers/models/routing')
  return data
}

export async function updateLLMModelRouting(assignments: ChatModelAssignments): Promise<LLMModelRouting> {
  const { data } = await api.put<LLMModelRouting>('/llm-providers/models/routing', assignments)
  return data
}

export async function probeLLMModel(id: number): Promise<LLMModelProbe> {
  const { data } = await api.post<LLMModelProbe>(`/llm-providers/models/${id}/probe`)
  return data
}

export async function createLLMModelConfig(payload: LLMModelConfigPayload): Promise<LLMModelConfig> {
  const { data } = await api.post<LLMModelConfig>('/llm-providers/models', payload)
  return data
}

export async function updateLLMModelConfig(id: number, payload: LLMModelConfigPayload): Promise<LLMModelConfig> {
  const { data } = await api.put<LLMModelConfig>(`/llm-providers/models/${id}`, payload)
  return data
}

export async function deleteLLMModelConfig(id: number): Promise<void> {
  await api.delete(`/llm-providers/models/${id}`)
}

export async function fetchLLMUsageSummary(): Promise<LLMUsageSummary[]> {
  const { data } = await api.get<LLMUsageSummary[]>('/llm-usage/summary')
  return data
}

export function resolveApiUrl(path: string): string {
  if (!path) {
    return path
  }
  if (/^(https?:)?\/\//i.test(path) || path.startsWith('data:') || path.startsWith('blob:')) {
    return path
  }
  const base = /^https?:\/\//i.test(apiBase) ? apiBase : window.location.origin
  try {
    // The campus gateway only forwards the session cookie under the app prefix.
    // Backend asset URLs start at /api/, even when the app is mounted elsewhere.
    const url = path.startsWith('/api/') ? apiBase + path.slice('/api'.length) : path
    return new URL(url, base).toString()
  } catch {
    return path
  }
}

function extractResponseDetail(payload: string, status: number): string {
  if (payload) {
    try {
      const parsed = JSON.parse(payload) as { detail?: unknown }
      if (typeof parsed.detail === 'string' && parsed.detail.trim()) {
        return parsed.detail
      }
      if (
        parsed.detail
        && typeof parsed.detail === 'object'
        && 'message' in parsed.detail
        && typeof parsed.detail.message === 'string'
        && parsed.detail.message.trim()
      ) {
        return parsed.detail.message
      }
    } catch {
      const trimmedPayload = payload.trim()
      if (status === 502 || status === 503 || status === 504) {
        return '服务暂时不可用，请稍后重试'
      }
      if (/^\s*</.test(trimmedPayload) || /<html[\s>]/i.test(trimmedPayload)) {
        return '请求失败，请稍后重试'
      }
      if (trimmedPayload) {
        return trimmedPayload
      }
    }
  }

  if (status === 502 || status === 503 || status === 504) {
    return '服务暂时不可用，请稍后重试'
  }

  return `Request failed with status ${status}`
}

function createSessionExpiredError(): Error {
  const error = new Error('登录已过期，请重新登录')
  error.name = 'SessionExpiredError'
  return error
}

function isSessionExpiredError(error: unknown): boolean {
  return error instanceof Error && error.name === 'SessionExpiredError'
}

export class StreamResponseError extends Error {
  status: number

  constructor(
    message: string, status: number, readonly code?: string,
    readonly retryAllowed = false, readonly resendAllowed = false,
    readonly currentVersion?: number,
    readonly originalRoleId?: number | null,
    readonly originalRoleDisplayName?: string | null,
    readonly roleRetryStatus?: ChatRetryRoleStatus,
  ) {
    super(message)
    this.name = 'StreamResponseError'
    this.status = status
  }
}

export class ChatGenerationInProgressError extends StreamResponseError {
  constructor(message: string, readonly activeRequestId: string) {
    super(message, 429, 'chat_generation_in_progress')
    this.name = 'ChatGenerationInProgressError'
  }
}

function streamResponseError(payload: string, status: number): StreamResponseError {
  const message = extractResponseDetail(payload, status)
  if (status === 409 || status === 429 || status === 502 || status === 503) {
    try {
      const detail = JSON.parse(payload)?.detail
      if (status === 409 && detail && typeof detail === 'object'
        && (detail.code === 'chat_retry_role_unavailable' || detail.code === 'chat_retry_role_mismatch')) {
        const originalRoleId = typeof detail.original_role_id === 'number' ? detail.original_role_id : null
        const originalRoleDisplayName = typeof detail.original_role_display_name === 'string'
          ? detail.original_role_display_name
          : null
        const roleRetryStatus: ChatRetryRoleStatus = detail.role_retry_status === 'available'
          || detail.role_retry_status === 'unavailable'
          ? detail.role_retry_status
          : 'none'
        return new StreamResponseError(
          message,
          status,
          detail.code,
          false,
          false,
          undefined,
          originalRoleId,
          originalRoleDisplayName,
          roleRetryStatus,
        )
      }
      if (status === 429 && detail?.code === 'chat_generation_in_progress'
        && typeof detail.active_request_id === 'string'
        && detail.active_request_id.length > 0 && detail.active_request_id.length <= 64) {
        return new ChatGenerationInProgressError(message, detail.active_request_id)
      }
      if ((status === 502 && detail?.code === 'image_recognition_failed')
        || (status === 503 && detail?.code === 'topic_classifier_unavailable')) {
        return new StreamResponseError(message, status, detail.code, false, true)
      }
      if (detail?.code === 'llm_quota_exhausted' || detail?.code === 'llm_quota_unavailable'
        || detail?.code === 'chat_queue_admission_refused') {
        return new StreamResponseError(message, status, detail.code)
      }
    } catch {
      // Proxies can return a plain-text or HTML error.
    }
  }
  return new StreamResponseError(message, status)
}

function teachBackResponseError(payload: string, status: number): StreamResponseError {
  const message = extractResponseDetail(payload, status)
  try {
    const detail = JSON.parse(payload)?.detail
    if (detail && typeof detail === 'object') {
      const code = typeof detail.code === 'string' ? detail.code : undefined
      const currentVersion = typeof detail.current_version === 'number' ? detail.current_version : undefined
      if (status === 429 && code === 'chat_generation_in_progress'
        && typeof detail.active_request_id === 'string'
        && detail.active_request_id.length > 0 && detail.active_request_id.length <= 64) {
        return new ChatGenerationInProgressError(message, detail.active_request_id)
      }
      const resendAllowed = status === 503 && code === 'topic_classifier_unavailable'
      return new StreamResponseError(message, status, code, false, resendAllowed, currentVersion)
    }
  } catch {
    // Plain-text or HTML proxy error.
  }
  return new StreamResponseError(message, status)
}

export async function controlTeachBack(
  conversationId: number,
  payload: TeachBackControlRequest,
  config?: { signal: AbortSignal; timeout: number },
): Promise<TeachBackSummary> {
  const { data } = await api.post<TeachBackSummary>(`/chat/${conversationId}/teach-back`, payload, config)
  return data
}

export async function retryCheckTeachBack(
  requestId: string,
  payload: TeachBackRetryCheckRequest,
): Promise<TeachBackRetryCheckResponse> {
  const { data } = await api.post<TeachBackRetryCheckResponse>(
    `/chat/requests/${encodeURIComponent(requestId)}/retry-check`,
    payload,
  )
  return data
}

const TEACH_BACK_ALLOWED_SSE_EVENTS = new Set(['meta', 'done', 'error'])

export async function streamTeachBack(
  conversationId: number,
  payload: TeachBackStreamRequest,
  onEvent: (event: StreamEvent) => void,
  options: StreamChatOptions = {},
): Promise<void> {
  const gen = generation()
  const opening = activeHistoryOpenTrace()
  const requestId = payload.request_id
  const maxAttempts = Math.max(0, options.retryAttempts ?? 2)
  let attempt = 0
  let completed = false
  let refreshed = false
  let resumeOnly = Boolean(options.resumeRequestId)
  let minimumVersion = payload.expected_version

  const bodyPayload: TeachBackStreamRequest = {
    episode_id: payload.episode_id,
    expected_version: payload.expected_version,
    request_id: requestId,
    message: payload.message,
    llm_model: payload.llm_model,
    explicit_model: Boolean(payload.explicit_model),
    deep_reasoning: Boolean(payload.deep_reasoning),
    ...(payload.retry_of ? { retry_of: payload.retry_of } : {}),
  }

  while (attempt <= maxAttempts) {
    let reader: ReadableStreamDefaultReader<Uint8Array> | null = null
    let sawDone = false
    try {
      options.signal?.throwIfAborted?.()
      if (options.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
      const resumeRequestId = resumeOnly || attempt > 0 ? options.resumeRequestId || requestId : undefined
      requireGeneration(gen)
      const path = resumeRequestId
        ? `${apiBase}/chat/stream/${encodeURIComponent(resumeRequestId)}`
        : `${apiBase}/chat/stream/teach-back/${encodeURIComponent(String(conversationId))}`
      const historyTrace = resumeRequestId && opening ? historyOpenTraceForUrl(path, opening) : undefined
      const response = await fetch(
        path,
        {
          method: resumeRequestId ? 'GET' : 'POST',
          signal: options.signal,
          headers: {
            Authorization: `Bearer ${getStoredAccessToken()}`,
            ...(historyTrace ? { [HISTORY_OPEN_TRACE_HEADER]: historyTrace.nextRequest() } : {}),
            ...(resumeRequestId ? {} : { 'Content-Type': 'application/json' }),
          },
          body: resumeRequestId ? undefined : JSON.stringify(bodyPayload),
        },
      )

      requireGeneration(gen)
      if (!response.ok || !response.body) {
        if (response.status === 401) {
          if (refreshed) throw createSessionExpiredError()
          refreshed = true
          resumeOnly = true
          try {
            await refreshAccessToken(false, historyTrace)
            continue
          } catch {
            throw createSessionExpiredError()
          }
        }
        if (resumeRequestId && response.status === 404) {
          throw new StreamResponseError('原请求已无法续接，请先查看学习记录。', 404, 'chat_resume_not_found')
        }
        const detail = await response.text().catch(() => '')
        throw teachBackResponseError(detail, response.status)
      }
      if (attempt > 0) {
        onEvent({ event: 'restart', data: { request_id: requestId, attempt } })
      }

      reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      while (true) {
        const { value, done } = await reader.read()
        requireGeneration(gen)
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const frames = buffer.split('\n\n')
        buffer = frames.pop() || ''
        for (const frame of frames) {
          const eventLine = frame.split('\n').find((line) => line.startsWith('event:'))
          const dataLine = frame.split('\n').find((line) => line.startsWith('data:'))
          if (!eventLine || !dataLine) continue
          const event = eventLine.replace('event:', '').trim()
          if (event === 'heartbeat' || !TEACH_BACK_ALLOWED_SSE_EVENTS.has(event)) {
            continue
          }
          const parsedData = JSON.parse(dataLine.replace('data:', '').trim()) as Record<string, unknown>
          if (
            parsedData.conversation_id !== conversationId
            || parsedData.episode_id !== payload.episode_id
            || parsedData.request_id !== requestId
            || typeof parsedData.version !== 'number'
            || !Number.isSafeInteger(parsedData.version)
            || parsedData.version < minimumVersion
          ) continue
          minimumVersion = parsedData.version
          if (event === 'error') {
            const code = typeof parsedData.code === 'string' ? parsedData.code : undefined
            const message = typeof parsedData.message === 'string' && parsedData.message.trim()
              ? parsedData.message
              : '这次没能核对，草稿已保留。'
            const retryAllowed = parsedData.retry_allowed === true
              && code !== 'teach_back_unverified'
              && code !== 'quota_settlement_unconfirmed'
            const resendAllowed = code === 'topic_classifier_unavailable' && parsedData.resend_allowed === true
            throw new StreamResponseError(message, 502, code, retryAllowed, resendAllowed)
          }
          if (event === 'done') {
            sawDone = true
            completed = true
          }
          onEvent({ event, data: parsedData })
        }
      }

      if (sawDone) return
      throw new Error('SSE stream interrupted before completion')
    } catch (error) {
      if (options.signal?.aborted) throw error
      if (isSessionExpiredError(error)) throw error
      if (error instanceof StreamResponseError || completed) throw error
      if (attempt >= maxAttempts) throw error
      attempt += 1
      await new Promise<void>((resolve, reject) => {
        const stop = () => {
          window.clearTimeout(timer)
          reject(new DOMException('Aborted', 'AbortError'))
        }
        const timer = window.setTimeout(() => {
          options.signal?.removeEventListener('abort', stop)
          resolve()
        }, options.retryDelayMs ?? 800 * attempt)
        options.signal?.addEventListener('abort', stop, { once: true })
        if (options.signal?.aborted) stop()
      })
    } finally {
      if (reader) {
        try {
          await reader.cancel()
        } catch {
          // ignore reader cancellation errors
        }
      }
    }
  }

  if (!completed) {
    throw new Error('SSE stream interrupted before completion')
  }
}

export async function streamChat(
  payload: StreamChatRequest,
  onEvent: (event: StreamEvent) => void,
  options: StreamChatOptions = {},
): Promise<void> {
  const gen = generation()
  const opening = activeHistoryOpenTrace()
  const requestId = typeof payload.request_id === 'string' && payload.request_id
    ? payload.request_id
    : (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `chat-${Date.now()}-${Math.random().toString(16).slice(2)}`)
  const nextPayload: StreamChatRequest = {
    ...payload,
    request_id: requestId,
  }
  const maxAttempts = Math.max(0, options.retryAttempts ?? 2)
  let attempt = 0
  let completed = false

  while (attempt <= maxAttempts) {
    let reader: ReadableStreamDefaultReader<Uint8Array> | null = null
    let sawDone = false
    try {
      options.signal?.throwIfAborted?.()
      if (options.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
      const resumeRequestId = options.resumeRequestId || (attempt > 0 ? requestId : undefined)
      requireGeneration(gen)
      const path = resumeRequestId
        ? `${apiBase}/chat/stream/${encodeURIComponent(resumeRequestId)}`
        : `${apiBase}/chat/stream${nextPayload.retry_of ? '/retry' : ''}`
      const historyTrace = resumeRequestId && opening ? historyOpenTraceForUrl(path, opening) : undefined
      const response = await fetch(path, {
        method: resumeRequestId ? 'GET' : 'POST',
        signal: options.signal,
        headers: {
          Authorization: `Bearer ${getStoredAccessToken()}`,
          ...(historyTrace ? { [HISTORY_OPEN_TRACE_HEADER]: historyTrace.nextRequest() } : {}),
          ...(payload.contextETag ? { 'If-Match': payload.contextETag } : {}),
        },
        body: resumeRequestId ? undefined : buildStreamChatFormData(nextPayload),
      })

      requireGeneration(gen)
      if (!response.ok || !response.body) {
        if (response.status === 401) {
          const error = await response.json().catch(() => null)
          requireGeneration(gen)
          if (isCampusSessionInvalidated(error)) {
            notifySessionExpired(CAMPUS_REOPEN, historyTrace?.id)
            throw createSessionExpiredError()
          }
          try {
            await refreshAccessToken(false, historyTrace)
            continue
          } catch {
            throw createSessionExpiredError()
          }
        }
        if (resumeRequestId && response.status === 404) {
          throw new StreamResponseError('原请求已无法续接，请先查看学习记录。', 404, 'chat_resume_not_found')
        }
        const detail = await response.text().catch(() => '')
        throw streamResponseError(detail, response.status)
      }
      if (attempt > 0) {
        onEvent({ event: 'restart', data: { request_id: requestId, attempt } })
      }

      reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      while (true) {
        const { value, done } = await reader.read()
        requireGeneration(gen)
        if (done) {
          break
        }
        buffer += decoder.decode(value, { stream: true })
        const frames = buffer.split('\n\n')
        buffer = frames.pop() || ''
        for (const frame of frames) {
          const eventLine = frame.split('\n').find((line) => line.startsWith('event:'))
          const dataLine = frame.split('\n').find((line) => line.startsWith('data:'))
          if (!eventLine || !dataLine) {
            continue
          }
          const event = eventLine.replace('event:', '').trim()
          if (event === 'heartbeat') {
            continue
          }
          const parsedEvent = {
            event,
            data: JSON.parse(dataLine.replace('data:', '').trim()),
          }
          if (event === 'error') {
            const code = typeof parsedEvent.data.code === 'string' ? parsedEvent.data.code : undefined
            throw new StreamResponseError(
              parsedEvent.data.message || '模型调用失败，请联系管理员老师或稍后再试。',
              502, code, (code === 'upstream_busy' || code === 'selected_model_unavailable') && parsedEvent.data.retry_allowed === true,
              parsedEvent.data.resend_allowed === true,
            )
          }
          if (event === 'done') {
            sawDone = true
            completed = true
          }
          onEvent(parsedEvent)
        }
      }

      if (sawDone) {
        return
      }
      throw new Error('SSE stream interrupted before completion')
    } catch (error) {
      if (options.signal?.aborted) {
        throw error
      }
      if (isSessionExpiredError(error)) {
        throw error
      }
      if (error instanceof StreamResponseError || completed) throw error
      if (attempt >= maxAttempts) {
        throw error
      }
      attempt += 1
      await new Promise<void>((resolve, reject) => {
        const stop = () => {
          window.clearTimeout(timer)
          reject(new DOMException('Aborted', 'AbortError'))
        }
        const timer = window.setTimeout(() => {
          options.signal?.removeEventListener('abort', stop)
          resolve()
        }, options.retryDelayMs ?? 800 * attempt)
        options.signal?.addEventListener('abort', stop, { once: true })
        if (options.signal?.aborted) stop()
      })
    } finally {
      if (reader) {
        try {
          await reader.cancel()
        } catch {
          // ignore reader cancellation errors
        }
      }
    }
  }

  if (!completed) {
    throw new Error('SSE stream interrupted before completion')
  }
}

export function buildStreamChatJsonPayload(payload: StreamChatRequest): Record<string, unknown> {
  const body: Record<string, unknown> = {
    subject: payload.subject,
    message: typeof payload.message === 'string' ? payload.message : '',
    deep_reasoning: Boolean(payload.deep_reasoning),
  }
  if (typeof payload.conversation_id === 'number') body.conversation_id = payload.conversation_id
  if (typeof payload.edit_message_id === 'number') body.edit_message_id = payload.edit_message_id
  if (typeof payload.request_id === 'string' && payload.request_id) body.request_id = payload.request_id
  if (payload.retry_of) body.retry_of = payload.retry_of
  if (payload.retry_image_message_id) body.retry_image_message_id = payload.retry_image_message_id
  if (typeof payload.llm_model === 'string' && payload.llm_model) body.llm_model = payload.llm_model
  if (payload.explicit_model) body.explicit_model = true
  // Only serialize retry_without_role when explicitly true to preserve legacy request fingerprints.
  if (payload.retry_without_role === true) {
    body.retry_without_role = true
    body.role_id = null
  } else if (typeof payload.role_id === 'number') {
    body.role_id = payload.role_id
  } else if (payload.role_id === null) {
    body.role_id = null
  }
  if (isValidQuestionInputOrigin(payload.question_input_origin)) {
    body.question_input_origin = payload.question_input_origin
  }
  return body
}

export function buildStreamChatFormData(payload: StreamChatRequest): FormData {
  const formData = new FormData()
  formData.append('subject', payload.subject)
  formData.append('message', typeof payload.message === 'string' ? payload.message : '')

  if (typeof payload.conversation_id === 'number') {
    formData.append('conversation_id', String(payload.conversation_id))
  }
  if (typeof payload.edit_message_id === 'number') {
    formData.append('edit_message_id', String(payload.edit_message_id))
  }

  if (typeof payload.request_id === 'string' && payload.request_id) {
    formData.append('request_id', payload.request_id)
  }
  if (payload.retry_of) formData.append('retry_of', payload.retry_of)
  if (payload.retry_image_message_id) formData.append('retry_image_message_id', String(payload.retry_image_message_id))

  if (typeof payload.llm_model === 'string' && payload.llm_model) {
    formData.append('llm_model', payload.llm_model)
  }
  if (payload.explicit_model) formData.append('explicit_model', 'true')
  formData.append('deep_reasoning', String(Boolean(payload.deep_reasoning)))

  // Only serialize retry_without_role when explicitly true to preserve legacy request fingerprints.
  if (payload.retry_without_role === true) {
    formData.append('retry_without_role', 'true')
  } else if (typeof payload.role_id === 'number') {
    formData.append('role_id', String(payload.role_id))
  }

  if (payload.image instanceof File) {
    formData.append('image', payload.image)
  }

  if (isValidQuestionInputOrigin(payload.question_input_origin)) {
    formData.append('question_input_origin', serializeQuestionInputOrigin(payload.question_input_origin))
  }

  return formData
}

export interface IncentiveSummary {
  total_points: number
  level: number
  next_level_points: number | null
  current_streak_days: number
  longest_streak_days: number
  badges: string[]
  counters: Record<string, number | string[]>
  has_unread_praise: boolean
}

export interface IncentiveGrant {
  points_awarded: number
  awarded_events: string[]
  new_badges: string[]
  level_up: number | null
  level: number
  total_points: number
  streak: number
}

export interface IncentiveReport {
  period: 'week' | 'month'
  event_counts: Record<string, number>
  subject_points: Record<string, number>
  daily_points: Array<{ date: string; points: number }>
  followup_rate: number
  early_resolve_rate: number
  narrative: string
}

export interface IncentivePraise {
  id: number
  content: string
  teacher_name: string
  points: number
  created_at: string
}

export interface TeacherIncentivePortrait {
  student_id: number
  student_name: string
  classroom_label: string | null
  total_points: number
  level: number
  current_streak_days: number
  weekly_learning_days: number
  weekly_followups: number
  quality_resolves: number
  last_praise_at: string | null
}

export interface IncentiveReflectionPage {
  student_id: number
  student_name: string
  items: Array<{
    id: number
    conversation_id: number | null
    subject: string | null
    reflection: string
    created_at: string
  }>
  total: number
  page: number
  page_size: number
}

export async function fetchIncentiveSummary(): Promise<IncentiveSummary> {
  const { data } = await api.get<IncentiveSummary>('/incentive/me/summary')
  return data
}

export async function fetchIncentiveReport(period: 'week' | 'month'): Promise<IncentiveReport> {
  const { data } = await api.get<IncentiveReport>('/incentive/me/report', { params: { period } })
  return data
}

export async function fetchIncentivePraises(): Promise<IncentivePraise[]> {
  const { data } = await api.get<IncentivePraise[]>('/incentive/me/praises')
  return data
}

export async function markIncentivePraisesRead(): Promise<IncentiveSummary> {
  const { data } = await api.post<IncentiveSummary>('/incentive/me/praises/read')
  return data
}

export async function fetchTeacherIncentivePortraits(classroomId?: number, signal?: AbortSignal): Promise<TeacherIncentivePortrait[]> {
  const { data } = await api.get<TeacherIncentivePortrait[]>('/incentive/teacher/portraits', {
    signal,
    params: typeof classroomId === 'number' ? { classroom_id: classroomId } : undefined,
  })
  return data
}

export async function fetchStudentReflections(studentId: number): Promise<IncentiveReflectionPage> {
  const { data } = await api.get<IncentiveReflectionPage>(`/incentive/teacher/students/${studentId}/reflections`)
  return data
}

export async function praiseStudent(studentId: number, content: string): Promise<IncentivePraise> {
  const { data } = await api.post<IncentivePraise>('/incentive/teacher/praise', {
    student_id: studentId,
    content,
  })
  return data
}

function readHeaderEtag(headers: unknown): string | null {
  if (!headers || typeof headers !== 'object') return null
  const record = headers as Record<string, unknown>
  const value = record.etag ?? record.ETag
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

export async function fetchQuestionProfilePreferences(signal?: AbortSignal): Promise<QuestionProfilePreferences> {
  const response = await api.get<QuestionProfilePreferences>('/question-profile/me/preferences', {
    signal,
    headers: { 'Cache-Control': 'no-store' },
  })
  const headerEtag = readHeaderEtag(response.headers)
  return {
    ...response.data,
    ai_enabled: Boolean(response.data.ai_enabled),
    etag: headerEtag || resolveRevisionTag(response.data.etag, response.data.revision),
  }
}

export async function updateQuestionProfilePreferences(
  payload: QuestionProfilePreferencesUpdatePayload,
  ifMatch: string,
): Promise<QuestionProfilePreferences> {
  const tag = ifMatch.trim()
  if (!tag) {
    throw new Error('缺少偏好修订版本，请刷新后重试')
  }
  const response = await api.put<QuestionProfilePreferences>('/question-profile/me/preferences', payload, {
    headers: {
      'If-Match': tag,
      'Cache-Control': 'no-store',
    },
  })
  const headerEtag = readHeaderEtag(response.headers)
  return {
    ...response.data,
    ai_enabled: Boolean(response.data.ai_enabled),
    etag: headerEtag || resolveRevisionTag(response.data.etag, response.data.revision),
  }
}

export async function fetchQuestionProfileSummary(
  subject: string,
  signal?: AbortSignal,
): Promise<QuestionProfileSummary> {
  const trimmed = subject.trim()
  if (!trimmed) {
    throw new Error('查询提问记录摘要必须指定学科')
  }
  const { data } = await api.get<QuestionProfileSummary>('/question-profile/me', {
    signal,
    params: { subject: trimmed },
    headers: { 'Cache-Control': 'no-store' },
  })
  return {
    ...data,
    distinct_conversations: typeof data.distinct_conversations === 'number' && Number.isFinite(data.distinct_conversations)
      ? Math.max(0, Math.trunc(data.distinct_conversations))
      : 0,
    known_conversations: typeof data.known_conversations === 'number' && Number.isFinite(data.known_conversations)
      ? Math.max(0, Math.trunc(data.known_conversations))
      : 0,
    observations: (data.observations || []).map((obs) => {
      const unit = normalizeObservationUnit(obs.unit)
      const feedbackRevision = typeof obs.feedback_revision === 'number'
        && Number.isInteger(obs.feedback_revision)
        && obs.feedback_revision >= 0
        ? obs.feedback_revision
        : 0
      return {
        ...obs,
        ...(typeof obs.observation_id === 'string' && obs.observation_id.trim()
          ? { observation_id: obs.observation_id.trim() }
          : {}),
        ...(unit ? { unit } : {}),
        rating: normalizeFeedbackRating(obs.rating),
        feedback_revision: feedbackRevision,
      }
    }),
  }
}

export async function submitQuestionProfileFeedback(
  payload: QuestionProfileFeedbackPayload,
  options: { ifMatchRevision?: number; signal?: AbortSignal } = {},
): Promise<QuestionProfileFeedbackResult> {
  const subject = payload.subject.trim()
  const observationId = payload.observation_id.trim()
  if (!subject) {
    throw new Error('提交画像反馈必须指定学科')
  }
  if (!observationId) {
    throw new Error('缺少画像观察标识，请刷新后重试')
  }
  if (payload.rating !== 'accurate' && payload.rating !== 'inaccurate' && payload.rating !== null) {
    throw new Error('无效的画像反馈取值')
  }
  const prevRevision = typeof options.ifMatchRevision === 'number'
    && Number.isInteger(options.ifMatchRevision)
    && options.ifMatchRevision >= 0
    ? options.ifMatchRevision
    : 0
  const { data } = await api.put<Partial<QuestionProfileFeedbackResult>>(
    '/question-profile/me/feedback',
    {
      subject,
      observation_id: observationId,
      rating: payload.rating,
    },
    {
      signal: options.signal,
      headers: {
        'If-Match': String(prevRevision),
        'Cache-Control': 'no-store',
      },
    },
  )
  const nextRevision = typeof data.feedback_revision === 'number'
    && Number.isInteger(data.feedback_revision)
    && data.feedback_revision >= 0
    ? data.feedback_revision
    : prevRevision + 1
  return {
    observation_id: typeof data.observation_id === 'string' && data.observation_id.trim()
      ? data.observation_id.trim()
      : observationId,
    rating: normalizeFeedbackRating(data.rating),
    feedback_revision: nextRevision,
  }
}

export interface QuestionProfileWorkerStatus {
  queue_depth: number
  queue_capacity: number
  counters: Record<string, number>
  completion_to_record_p95_seconds: number | null
}

export type QuestionProfilePilotSubject = '物理' | '语文'

export type QuestionProfileAdminReasonCode =
  | 'start_pilot'
  | 'adjust_scope'
  | 'pause_pilot'
  | 'rollback'

export interface QuestionProfileAdminStatus {
  enabled: boolean
  all_students: boolean
  subjects: QuestionProfilePilotSubject[]
  classroom_ids: number[]
  student_ids: number[]
  revision: number
  etag: string
  updated_at: string | null
  worker: QuestionProfileWorkerStatus | null
}

export interface QuestionProfileAdminConfigPayload {
  enabled: boolean
  all_students: boolean
  subjects: QuestionProfilePilotSubject[]
  classroom_ids: number[]
  student_ids: number[]
  reason_code: QuestionProfileAdminReasonCode
}

function normalizePositiveIntList(value: unknown): number[] {
  if (!Array.isArray(value)) return []
  const unique = new Set<number>()
  for (const item of value) {
    if (typeof item === 'number' && Number.isSafeInteger(item) && item > 0) {
      unique.add(item)
    }
  }
  return Array.from(unique)
}

function normalizePilotSubjects(value: unknown): QuestionProfilePilotSubject[] {
  if (!Array.isArray(value)) return []
  const unique = new Set<QuestionProfilePilotSubject>()
  for (const item of value) {
    if (item === '物理' || item === '语文') {
      unique.add(item)
    }
  }
  return Array.from(unique)
}

function normalizeWorkerStatus(raw: unknown): QuestionProfileWorkerStatus | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const record = raw as Record<string, unknown>
  const queueDepth = typeof record.queue_depth === 'number' && Number.isFinite(record.queue_depth)
    ? Math.max(0, Math.trunc(record.queue_depth))
    : 0
  const queueCapacity = typeof record.queue_capacity === 'number' && Number.isFinite(record.queue_capacity)
    ? Math.max(0, Math.trunc(record.queue_capacity))
    : 0
  const counters: Record<string, number> = {}
  if (record.counters && typeof record.counters === 'object' && !Array.isArray(record.counters)) {
    for (const [key, val] of Object.entries(record.counters as Record<string, unknown>)) {
      if (typeof val === 'number' && Number.isFinite(val)) {
        counters[key] = Math.max(0, Math.trunc(val))
      }
    }
  }
  const p95 = typeof record.completion_to_record_p95_seconds === 'number'
    && Number.isFinite(record.completion_to_record_p95_seconds)
    ? record.completion_to_record_p95_seconds
    : null
  return {
    queue_depth: queueDepth,
    queue_capacity: queueCapacity,
    counters,
    completion_to_record_p95_seconds: p95,
  }
}

function normalizeQuestionProfileAdminStatus(
  data: Partial<QuestionProfileAdminStatus> | null | undefined,
  headers: unknown,
): QuestionProfileAdminStatus {
  const revision = typeof data?.revision === 'number'
    && Number.isInteger(data.revision)
    && data.revision >= 0
    ? data.revision
    : 0
  const headerEtag = readHeaderEtag(headers)
  const etag = headerEtag || resolveRevisionTag(undefined, revision)
  return {
    enabled: Boolean(data?.enabled),
    all_students: Boolean(data?.all_students),
    subjects: normalizePilotSubjects(data?.subjects),
    classroom_ids: normalizePositiveIntList(data?.classroom_ids),
    student_ids: normalizePositiveIntList(data?.student_ids),
    revision,
    etag,
    updated_at: typeof data?.updated_at === 'string' && data.updated_at.trim()
      ? data.updated_at.trim()
      : null,
    worker: normalizeWorkerStatus(data?.worker),
  }
}

export async function fetchQuestionProfileAdminStatus(
  signal?: AbortSignal,
): Promise<QuestionProfileAdminStatus> {
  const response = await api.get<Partial<QuestionProfileAdminStatus>>('/question-profile/admin/status', {
    signal,
    headers: { 'Cache-Control': 'no-store' },
  })
  return normalizeQuestionProfileAdminStatus(response.data, response.headers)
}

export async function updateQuestionProfileAdminConfig(
  payload: QuestionProfileAdminConfigPayload,
  ifMatch: string,
): Promise<QuestionProfileAdminStatus> {
  const tag = typeof ifMatch === 'string' ? ifMatch.trim() : ''
  const unwrapped = tag.startsWith('"') && tag.endsWith('"') ? tag.slice(1, -1) : tag
  if (!tag || !/^\d{1,18}$/.test(unwrapped)) {
    throw new Error('缺少有效的配置修订版本，请刷新后重试')
  }
  const body: QuestionProfileAdminConfigPayload = {
    enabled: Boolean(payload.enabled),
    all_students: Boolean(payload.all_students),
    subjects: normalizePilotSubjects(payload.subjects),
    classroom_ids: normalizePositiveIntList(payload.classroom_ids),
    student_ids: normalizePositiveIntList(payload.student_ids),
    reason_code: payload.reason_code,
  }
  const response = await api.put<Partial<QuestionProfileAdminStatus>>(
    '/question-profile/admin/config',
    body,
    {
      headers: {
        'If-Match': tag,
        'Content-Type': 'application/json',
        'Cache-Control': 'no-store',
      },
    },
  )
  return normalizeQuestionProfileAdminStatus(response.data, response.headers)
}

export async function fetchAdminStudentQuestionProfileSummary(
  studentId: number,
  subject: string,
  signal?: AbortSignal,
): Promise<AdminQuestionProfileSummary> {
  if (!Number.isSafeInteger(studentId) || studentId <= 0) {
    throw new Error('无效的学生标识')
  }
  const trimmed = subject.trim()
  if (!trimmed) {
    throw new Error('查询学生提问画像必须指定学科')
  }
  const { data } = await api.get<unknown>(`/question-profile/admin/students/${studentId}`, {
    signal,
    params: { subject: trimmed },
    headers: { 'Cache-Control': 'no-store' },
  })
  return sanitizeAdminQuestionProfileSummary(data)
}

export async function fetchQuestionProfileEvidence(
  subject: string,
  options: { cursor?: string | null; limit?: number; signal?: AbortSignal } = {},
): Promise<QuestionProfileEvidencePage> {
  const trimmed = subject.trim()
  if (!trimmed) {
    throw new Error('查询提问证据必须指定学科')
  }
  const limit = Math.min(30, Math.max(1, options.limit ?? 10))
  const params: Record<string, string | number> = { subject: trimmed, limit }
  if (options.cursor) params.cursor = options.cursor
  const { data } = await api.get<QuestionProfileEvidencePage>('/question-profile/me/evidence', {
    signal: options.signal,
    params,
    headers: { 'Cache-Control': 'no-store' },
  })
  return {
    items: (data.items || []).map((item) => ({
      ...item,
      etag: resolveRevisionTag(item.etag, item.revision),
    })),
    next_cursor: typeof data.next_cursor === 'string' && data.next_cursor.trim()
      ? data.next_cursor.trim()
      : null,
  }
}

export async function patchQuestionProfileEvidence(
  evidenceId: number,
  payload: QuestionProfileCorrectionPayload,
  ifMatch: string,
): Promise<QuestionProfileEvidenceItem> {
  const tag = ifMatch.trim()
  if (!tag) {
    throw new Error('缺少证据修订版本，请刷新后重试')
  }
  const body = payload.action === 'correct'
    ? { action: 'correct', reason_code: payload.reason_code }
    : { action: 'undo_correction' }
  const response = await api.patch<QuestionProfileEvidenceItem>(
    `/question-profile/me/evidence/${evidenceId}`,
    body,
    {
      headers: {
        'If-Match': tag,
        'Cache-Control': 'no-store',
      },
    },
  )
  const headerEtag = readHeaderEtag(response.headers)
  return {
    ...response.data,
    etag: headerEtag || resolveRevisionTag(response.data.etag, response.data.revision),
  }
}

export async function deleteQuestionProfileEvidenceItem(
  evidenceId: number,
  ifMatch: string,
): Promise<void> {
  const tag = ifMatch.trim()
  if (!tag) {
    throw new Error('删除单条记录需要当前修订版本，请刷新后重试')
  }
  await api.delete(`/question-profile/me/evidence/${evidenceId}`, {
    headers: {
      'If-Match': tag,
      'Cache-Control': 'no-store',
    },
  })
}

export async function deleteQuestionProfileSubjectEvidence(
  subject: string,
  ifMatch: string,
): Promise<string | null> {
  const trimmed = subject.trim()
  if (!trimmed) {
    throw new Error('按学科删除必须指定有效学科，不能省略学科参数')
  }
  const tag = ifMatch.trim()
  if (!tag) {
    throw new Error('按学科删除需要当前偏好修订版本，请刷新后重试')
  }
  const response = await api.delete('/question-profile/me/evidence', {
    params: { subject: trimmed },
    headers: {
      'If-Match': tag,
      'Cache-Control': 'no-store',
    },
  })
  return readHeaderEtag(response.headers)
}

export async function deleteAllQuestionProfileEvidence(
  ifMatch: string,
  generationValue: number,
): Promise<string | null> {
  const tag = ifMatch.trim()
  if (!tag) {
    throw new Error('全部删除需要当前偏好修订版本，请刷新后重试')
  }
  if (!Number.isInteger(generationValue) || generationValue < 0) {
    throw new Error('全部删除需要有效的授权世代')
  }
  const response = await api.delete('/question-profile/me/evidence', {
    params: { scope: 'all', generation: generationValue },
    headers: {
      'If-Match': tag,
      'Cache-Control': 'no-store',
    },
  })
  return readHeaderEtag(response.headers)
}
