<script setup lang="ts">
import axios from 'axios'
import { ElMessage } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '../stores/auth'
import {
  deleteAllQuestionProfileEvidence,
  deleteQuestionProfileEvidenceItem,
  deleteQuestionProfileSubjectEvidence,
  fetchQuestionProfileEvidence,
  fetchQuestionProfilePreferences,
  fetchQuestionProfileSummary,
  patchQuestionProfileEvidence,
  submitQuestionProfileFeedback,
  updateQuestionProfilePreferences,
} from '../utils/api'
import {
  AUTH_BOUNDARY_EVENT,
  AUTH_BOUNDARY_KEY,
  generation,
  GENERATION_KEY,
  SESSION_EXPIRED_EVENT,
} from '../utils/authSession'
import {
  canStudentEnableRecording,
  clearGrowthReturnState,
  consumeGrowthReturnState,
  DEFAULT_PILOT_SUBJECTS,
  formatActionLabel,
  formatCampusTime,
  formatCorrectionBadge,
  formatObservationComparison,
  formatObservationCounts,
  formatSourceStatus,
  formatSummaryWindowMeta,
  formatUptakeStatus,
  isLegacyLocalOnlyNotice,
  isPilotAvailable,
  QUESTION_PROFILE_CORRECTION_OPTIONS,
  QUESTION_PROFILE_NOTICE_VERSION,
  QUESTION_PROFILE_TRIAL_DISCLAIMER,
  resolveAvailableSubjects,
  resolveRevisionTag,
  saveGrowthReturnState,
  shouldShowQuestionProfileCard,
  toggleFeedbackRating,
  type EvidenceCorrectionCode,
  type QuestionProfileEvidenceItem,
  type QuestionProfileObservation,
  type QuestionProfilePreferences,
  type QuestionProfileSummary,
} from '../utils/questionProfile'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const available = ref(false)
const loadingPrefs = ref(false)
const loadingSubject = ref(false)
const loadingMoreEvidence = ref(false)
const savingPreference = ref(false)
const loadError = ref('')
const subjectError = ref('')
const postMutationNotice = ref('')
const lastReloadTargetCount = ref(10)

const preferences = ref<QuestionProfilePreferences | null>(null)
const activeSubject = ref<string>('物理')
const summary = ref<QuestionProfileSummary | null>(null)
const evidenceItems = ref<QuestionProfileEvidenceItem[]>([])
const nextCursor = ref<string | null>(null)
const evidenceExpanded = ref(false)
const showAllObservations = ref(false)
const statusAnnouncement = ref('')
const optInAiEnabled = ref(false)
const feedbackPendingIds = ref<Set<string>>(new Set())
const feedbackErrors = ref<Record<string, { message: string; stale: boolean }>>({})
const feedbackControllers = new Map<string, AbortController>()

// Settings dialog state
const settingsDialogOpen = ref(false)
const settingsConflictError = ref('')

// Pause / opt-out confirm dialog (supports partial success: paused ok, delete failed/409)
const pauseDialogOpen = ref(false)
const pauseProcessing = ref(false)
const pauseStepDone = ref(false)
const pauseDeleteError = ref('')
const pauseDeleteNeedsRefresh = ref(false)

// Correction dialog state (keeps only minimal target ref + non-sensitive choice on 4xx/409/503)
type EvidenceTargetRef = { id: number; etag: string | null }
const correctionDialogOpen = ref(false)
const correctionTarget = ref<EvidenceTargetRef | null>(null)
const selectedCorrectionCode = ref<EvidenceCorrectionCode>('wrong_source')
const correctionSubmitting = ref(false)
const correctionRefreshing = ref(false)
const correctionError = ref('')
const correctionNeedsRefresh = ref(false)
const correctionMissingTarget = ref(false)
const undoingEvidenceIds = ref<Set<number>>(new Set())

const MAX_TARGET_LOOKUP_PAGES = 10

// Delete dialog state (rebinds minimal target ref & requires successful refresh after 409)
type DeleteMode = 'item' | 'subject' | 'all'
const deleteDialogOpen = ref(false)
const deleteMode = ref<DeleteMode>('item')
const deleteTargetItem = ref<EvidenceTargetRef | null>(null)
const deleteAllConfirmed = ref(false)
const deleteSubmitting = ref(false)
const deleteRefreshing = ref(false)
const deleteError = ref('')
const deleteNeedsRefresh = ref(false)
const deleteMissingTarget = ref(false)

let activeController: AbortController | null = null
let subjectController: AbortController | null = null
let paginationController: AbortController | null = null
let requestEpoch = 0
let subjectViewEpoch = 0
let subjectReadEpoch = 0
let correctionDialogEpoch = 0
let deleteDialogEpoch = 0

const isStudent = computed(() => auth.user?.role === 'student')
const pilotAvailable = computed(() => isPilotAvailable(preferences.value))
const availableSubjects = computed(() => resolveAvailableSubjects(preferences.value))
const deletableSubjects = computed(() => (
  availableSubjects.value.length ? availableSubjects.value : [...DEFAULT_PILOT_SUBJECTS]
))
const canEnableRecord = computed(() => canStudentEnableRecording(preferences.value))
const recordEnabled = computed(() => Boolean(preferences.value?.record_enabled))
const aiEnabled = computed(() => Boolean(preferences.value?.ai_enabled))
const isLegacyNotice = computed(() => isLegacyLocalOnlyNotice(preferences.value))
const currentPrefTag = computed(() => resolveRevisionTag(preferences.value?.etag, preferences.value?.revision))
const hasMoreEvidence = computed(() => Boolean(nextCursor.value))
const windowMetaText = computed(() => (
  summary.value ? formatSummaryWindowMeta(summary.value, activeSubject.value, 'student') : ''
))

const visibleObservations = computed(() => {
  const list = summary.value?.observations || []
  return showAllObservations.value ? list : list.slice(0, 2)
})

const hasHiddenObservations = computed(() => (summary.value?.observations?.length || 0) > 2)

const statusBadgeText = computed(() => {
  if (!preferences.value) return '○ 未开启'
  if (!pilotAvailable.value) return '○ 试点已暂停'
  if (!recordEnabled.value) return '○ 默认关闭'
  return '● 记录已开启'
})

const summaryHeadlineCopy = computed(() => {
  if (!preferences.value) return ''
  if (!pilotAvailable.value) {
    return '校方当前已暂停提问记录试点，不影响正常答疑。你仍可随时关闭保存或删除已有提问记录。'
  }
  if (!recordEnabled.value) {
    const subjectsLabel = availableSubjects.value.join('、') || '物理、语文'
    return `默认关闭，不影响当前答疑与成绩。开启后按近 28 天${subjectsLabel}合规新提问自然更新，记录不足时显示积累中。摘要仅本人和管理员可见，教师暂不可见。`
  }
  const st = summary.value?.status
  if (st === 'no_evidence') {
    return '这个学科暂时还没有可核对的提问记录。只有在开启记录后完成的合规普通答疑才会生成记录。'
  }
  if (st === 'collecting') {
    return '正在积累提问，记录足够后会自动更新。'
  }
  if (st === 'disabled') {
    return '当前未开启提问记录。原有答疑体验保持不变。'
  }
  return ''
})

function isSameAuthContext(opEpoch: number, opGen: string, opUserId: number | undefined): boolean {
  return opEpoch === requestEpoch
    && generation() === opGen
    && auth.user?.id === opUserId
    && auth.user?.role === 'student'
}

function isSameSubjectContext(
  opEpoch: number,
  opGen: string,
  opUserId: number | undefined,
  subject: string,
  viewEpoch?: number,
): boolean {
  if (!isSameAuthContext(opEpoch, opGen, opUserId)) return false
  if (activeSubject.value !== subject) return false
  if (viewEpoch !== undefined && subjectViewEpoch !== viewEpoch) return false
  return true
}

type ProtectiveClearReason = 'pilot_disabled' | 'recording_paused' | 'temporarily_unreadable' | 'prefs_failed'
type ReadDenialReason = 'pilot_disabled' | 'recording_paused' | 'temporarily_unreadable'

function classifyReadDenialReason(
  prefs: QuestionProfilePreferences | null,
  subject: string,
): ReadDenialReason {
  if (!prefs || !prefs.pilot_available || !resolveAvailableSubjects(prefs).includes(subject)) {
    return 'pilot_disabled'
  }
  if (!prefs.record_enabled) {
    return 'recording_paused'
  }
  return 'temporarily_unreadable'
}

function formatItemDialogReadError(dialog: 'correction' | 'delete', reason: ProtectiveClearReason): string {
  if (reason === 'pilot_disabled') {
    return dialog === 'correction'
      ? '当前提问记录试点已暂停或你暂无该学科读取权限，无法继续更正（服务端原记录并未判定为已删除）。你可关闭弹窗后在页面关闭保存或删除全部记录。'
      : '当前提问记录试点已暂停或你暂无该学科读取权限，无法继续核对单条记录（服务端原记录并未判定为已删除）。你可关闭弹窗后使用页面的全部删除或退订入口。'
  }
  if (reason === 'recording_paused') {
    return dialog === 'correction'
      ? '你已暂停保存提问记录，无法继续核对或更正该条记录（原记录并未判定为已删除）。'
      : '你已暂停保存提问记录，无法继续核对单条记录（原记录并未判定为已删除）。你可关闭弹窗后使用全部删除入口。'
  }
  if (reason === 'temporarily_unreadable') {
    return '暂时无法读取这条记录，请刷新后再试。'
  }
  return dialog === 'correction'
    ? '刷新最新版本失败，暂时无法确认当前权限，已先隐藏旧摘要与记录；你的选择仍保留在这里，请稍后重试刷新。'
    : '刷新最新版本失败，暂时无法确认当前权限，已先隐藏旧摘要与记录，请稍后重试刷新。'
}

type SubjectReadContext = {
  opEpoch: number
  opGen: string
  opUserId: number | undefined
  subject: string
  viewEpoch: number
  subEpoch?: number
  requireReadable?: boolean
  isOperationActive?: () => boolean
}

function isSubjectReadValid(ctx: SubjectReadContext): boolean {
  if (!isSameSubjectContext(ctx.opEpoch, ctx.opGen, ctx.opUserId, ctx.subject, ctx.viewEpoch)) {
    return false
  }
  if (ctx.subEpoch !== undefined && ctx.subEpoch !== subjectReadEpoch) {
    return false
  }
  if (ctx.requireReadable !== false && (!preferences.value?.pilot_available || !preferences.value?.record_enabled)) {
    return false
  }
  if (ctx.isOperationActive && !ctx.isOperationActive()) {
    return false
  }
  return true
}

function invalidateOpenItemDialogs(reason: ProtectiveClearReason) {
  if (correctionDialogOpen.value && correctionTarget.value && !correctionMissingTarget.value) {
    correctionTarget.value = { id: correctionTarget.value.id, etag: null }
    correctionNeedsRefresh.value = true
    correctionError.value = formatItemDialogReadError('correction', reason)
  }
  if (deleteDialogOpen.value && deleteMode.value === 'item' && deleteTargetItem.value && !deleteMissingTarget.value) {
    deleteTargetItem.value = { id: deleteTargetItem.value.id, etag: null }
    deleteNeedsRefresh.value = true
    deleteError.value = formatItemDialogReadError('delete', reason)
  }
}

function clearFeedbackState() {
  for (const controller of feedbackControllers.values()) {
    controller.abort()
  }
  feedbackControllers.clear()
  feedbackPendingIds.value = new Set()
  feedbackErrors.value = {}
}

function invalidateSubjectReads() {
  subjectReadEpoch += 1
  subjectController?.abort()
  subjectController = null
  paginationController?.abort()
  paginationController = null
  clearFeedbackState()
  loadingSubject.value = false
  loadingMoreEvidence.value = false
}

function handleCorrectionDialogClose() {
  correctionDialogEpoch += 1
  correctionTarget.value = null
  correctionSubmitting.value = false
  correctionRefreshing.value = false
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  correctionMissingTarget.value = false
}

function handleDeleteDialogClose() {
  deleteDialogEpoch += 1
  deleteTargetItem.value = null
  deleteSubmitting.value = false
  deleteRefreshing.value = false
  deleteAllConfirmed.value = false
  deleteError.value = ''
  deleteNeedsRefresh.value = false
  deleteMissingTarget.value = false
}

function closeSubjectScopedDialogs() {
  if (correctionDialogOpen.value) {
    correctionDialogOpen.value = false
    handleCorrectionDialogClose()
  }
  if (deleteDialogOpen.value && (deleteMode.value === 'item' || deleteMode.value === 'subject')) {
    deleteDialogOpen.value = false
    handleDeleteDialogClose()
  }
}

function abortInFlight() {
  activeController?.abort()
  activeController = null
  invalidateSubjectReads()
}

function clearLocalProfileView(protectiveReason?: ProtectiveClearReason) {
  invalidateSubjectReads()
  summary.value = null
  evidenceItems.value = []
  nextCursor.value = null
  evidenceExpanded.value = false
  showAllObservations.value = false
  if (protectiveReason) {
    invalidateOpenItemDialogs(protectiveReason)
  }
}

function resetAllState() {
  requestEpoch += 1
  subjectViewEpoch += 1
  abortInFlight()
  available.value = false
  loadingPrefs.value = false
  savingPreference.value = false
  loadError.value = ''
  subjectError.value = ''
  postMutationNotice.value = ''
  lastReloadTargetCount.value = 10
  preferences.value = null
  summary.value = null
  evidenceItems.value = []
  nextCursor.value = null
  evidenceExpanded.value = false
  showAllObservations.value = false
  optInAiEnabled.value = false
  settingsDialogOpen.value = false
  settingsConflictError.value = ''
  pauseDialogOpen.value = false
  pauseProcessing.value = false
  pauseStepDone.value = false
  pauseDeleteError.value = ''
  pauseDeleteNeedsRefresh.value = false
  correctionDialogOpen.value = false
  handleCorrectionDialogClose()
  undoingEvidenceIds.value = new Set()
  deleteDialogOpen.value = false
  handleDeleteDialogClose()
  statusAnnouncement.value = ''
}

function extractHttpStatus(error: unknown): number | null {
  if (axios.isAxiosError(error)) {
    return error.response?.status ?? null
  }
  return null
}

function extractApiMessage(error: unknown, fallback: string): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail
    if (typeof detail === 'string' && detail.trim()) return detail.trim()
    if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message.trim()) {
      return detail.message.trim()
    }
  }
  if (error instanceof Error && error.message.trim()) return error.message.trim()
  return fallback
}

async function loadProfile(options: { preserveReturn?: boolean } = {}): Promise<boolean> {
  if (!isStudent.value || !auth.accessToken) {
    resetAllState()
    return false
  }
  const opEpoch = ++requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  abortInFlight()
  const controller = new AbortController()
  activeController = controller
  loadingPrefs.value = true
  loadError.value = ''

  try {
    const prefs = await fetchQuestionProfilePreferences(controller.signal)
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return false
    preferences.value = prefs
    available.value = shouldShowQuestionProfileCard(prefs)
    if (!available.value) {
      clearLocalProfileView('pilot_disabled')
      return true
    }

    const subjects = resolveAvailableSubjects(prefs)
    const fallbackSubjects = subjects.length ? subjects : [...DEFAULT_PILOT_SUBJECTS]
    const querySubject = typeof route.query.subject === 'string' ? route.query.subject.trim() : ''
    const returnState = options.preserveReturn ? consumeGrowthReturnState(auth.user?.id) : null
    const preferredSubject = returnState?.subject || querySubject || activeSubject.value
    const resolvedSubject = fallbackSubjects.includes(preferredSubject) ? preferredSubject : fallbackSubjects[0]
    if (resolvedSubject !== activeSubject.value) {
      subjectViewEpoch += 1
      activeSubject.value = resolvedSubject
    }

    // Short-circuit detail reads whenever global pilot is unavailable or recording is disabled.
    if (prefs.pilot_available && prefs.record_enabled && subjects.includes(activeSubject.value)) {
      const ok = await loadSubjectData(activeSubject.value, { epoch: opEpoch })
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return false
      if (ok && returnState) {
        evidenceExpanded.value = true
        await nextTick()
        window.scrollTo({ top: returnState.scrollY, behavior: 'auto' })
        if (returnState.expandedEvidenceId) {
          const targetBtn = document.getElementById(`qp-locate-${returnState.expandedEvidenceId}`)
          targetBtn?.focus()
        }
      }
      return ok
    }
    clearLocalProfileView(classifyReadDenialReason(prefs, activeSubject.value))
    return true
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId) || controller.signal.aborted) return false
    const status = extractHttpStatus(error)
    // 404/403 means feature disabled or student not in pilot: keep original growth page quiet.
    if (status === 404 || status === 403) {
      available.value = false
      preferences.value = null
      clearLocalProfileView('pilot_disabled')
      return false
    }
    available.value = true
    clearLocalProfileView('prefs_failed')
    loadError.value = '提问记录状态暂时无法加载，不影响查看其他成长数据。'
    return false
  } finally {
    if (opEpoch === requestEpoch) {
      loadingPrefs.value = false
    }
  }
}

type SubjectFetchStatus = 'ok' | 'disabled' | 'unreadable' | 'failed' | 'aborted'

type VisibilityCheckResult =
  | { status: 'visible' }
  | { status: 'disabled'; reason: 'pilot_disabled' | 'recording_paused' }
  | { status: 'failed' }
  | { status: 'aborted' }

async function verifySubjectVisibility(
  subject: string,
  ctx: {
    opEpoch: number
    opGen: string
    opUserId: number | undefined
    viewEpoch?: number
    stillActive?: () => boolean
  },
): Promise<VisibilityCheckResult> {
  try {
    const freshPrefs = await fetchQuestionProfilePreferences()
    if (
      !isSameSubjectContext(ctx.opEpoch, ctx.opGen, ctx.opUserId, subject, ctx.viewEpoch)
      || (ctx.stillActive && !ctx.stillActive())
    ) {
      return { status: 'aborted' }
    }
    preferences.value = freshPrefs
    available.value = shouldShowQuestionProfileCard(freshPrefs)
    if (!freshPrefs.pilot_available || !resolveAvailableSubjects(freshPrefs).includes(subject)) {
      clearLocalProfileView('pilot_disabled')
      return { status: 'disabled', reason: 'pilot_disabled' }
    }
    if (!freshPrefs.record_enabled) {
      clearLocalProfileView('recording_paused')
      return { status: 'disabled', reason: 'recording_paused' }
    }
    return { status: 'visible' }
  } catch (error) {
    if (
      !isSameSubjectContext(ctx.opEpoch, ctx.opGen, ctx.opUserId, subject, ctx.viewEpoch)
      || (ctx.stillActive && !ctx.stillActive())
    ) {
      return { status: 'aborted' }
    }
    const status = extractHttpStatus(error)
    if (status === 403 || status === 404) {
      if (preferences.value) {
        preferences.value = { ...preferences.value, pilot_available: false, available_subjects: [] }
        available.value = shouldShowQuestionProfileCard(preferences.value)
      }
      clearLocalProfileView('pilot_disabled')
      return { status: 'disabled', reason: 'pilot_disabled' }
    }
    // Fail closed on unknown permission status (e.g. 503): hide stale summary/evidence/cursor until re-verified.
    clearLocalProfileView('prefs_failed')
    subjectError.value = postMutationNotice.value
      ? `${postMutationNotice.value}，但当前暂时无法确认提问记录权限，已先隐藏旧结论。请稍后重试读取（不会重复提交刚才的操作）。`
      : '暂时无法确认当前提问记录权限，已先隐藏旧摘要与记录。请稍后重试读取。'
    return { status: 'failed' }
  }
}

type SyncReadDenialOutcome = ReadDenialReason | 'failed' | 'aborted'

async function syncDisabledStateAfterRead(
  opEpoch: number,
  opGen: string,
  opUserId: number | undefined,
  subject: string,
  viewEpoch: number,
): Promise<SyncReadDenialOutcome> {
  if (!isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch)) {
    return 'aborted'
  }
  clearLocalProfileView('temporarily_unreadable')
  const syncReadEpoch = subjectReadEpoch
  const vis = await verifySubjectVisibility(subject, {
    opEpoch,
    opGen,
    opUserId,
    viewEpoch,
    stillActive: () => syncReadEpoch === subjectReadEpoch,
  })
  if (vis.status === 'aborted') return 'aborted'
  if (vis.status === 'disabled') return vis.reason
  if (vis.status === 'failed') return 'failed'
  // Preferences 200 confirms subject is still readable despite read 403/404 or disabled summary (G4).
  invalidateOpenItemDialogs('temporarily_unreadable')
  subjectError.value = postMutationNotice.value
    ? `${postMutationNotice.value}，但当前暂时无法读取这条记录，已先隐藏旧结论。请稍后重试读取（不会重复提交刚才的操作）。`
    : '暂时无法读取当前记录，已先隐藏旧摘要与记录，请刷新后再试。'
  return 'temporarily_unreadable'
}

async function fetchSubjectRange(
  subject: string,
  opts: {
    epoch?: number
    minLoadedCount?: number
    postMutationLabel?: string
    showLoading?: boolean
    isOperationActive?: () => boolean
  } = {},
): Promise<SubjectFetchStatus> {
  if (!preferences.value?.pilot_available || !preferences.value?.record_enabled) {
    clearLocalProfileView(classifyReadDenialReason(preferences.value, subject))
    return 'disabled'
  }
  const opEpoch = opts.epoch ?? requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const viewEpoch = subjectViewEpoch
  const showLoading = opts.showLoading ?? true
  if (!isSubjectReadValid({ opEpoch, opGen, opUserId, subject, viewEpoch, isOperationActive: opts.isOperationActive })) {
    return 'aborted'
  }
  const minLoadedCount = Math.max(0, opts.minLoadedCount ?? 0)
  invalidateSubjectReads()
  const subEpoch = subjectReadEpoch
  const scopeCtx: SubjectReadContext = { opEpoch, opGen, opUserId, subject, viewEpoch, subEpoch }
  const commitCtx: SubjectReadContext = { ...scopeCtx, isOperationActive: opts.isOperationActive }
  const controller = new AbortController()
  subjectController = controller
  if (showLoading) {
    loadingSubject.value = true
    subjectError.value = ''
    showAllObservations.value = false
  }

  try {
    const [summaryData, evidenceData] = await Promise.all([
      fetchQuestionProfileSummary(subject, controller.signal),
      fetchQuestionProfileEvidence(subject, { limit: 10, signal: controller.signal }),
    ])
    if (!isSubjectReadValid(scopeCtx)) {
      return 'aborted'
    }
    if (summaryData.status === 'disabled') {
      const synced = await syncDisabledStateAfterRead(opEpoch, opGen, opUserId, subject, viewEpoch)
      if (synced === 'aborted') return 'aborted'
      if (synced === 'failed') return 'failed'
      return synced === 'temporarily_unreadable' ? 'unreadable' : 'disabled'
    }

    const loadedItems: QuestionProfileEvidenceItem[] = [...(evidenceData.items || [])]
    let cursor: string | null = evidenceData.next_cursor ?? null
    if (loadedItems.length === 0 && !cursor && summaryData.status !== 'no_evidence') {
      const vis = await verifySubjectVisibility(subject, {
        opEpoch,
        opGen,
        opUserId,
        viewEpoch,
        stillActive: () => subEpoch === subjectReadEpoch,
      })
      if (vis.status === 'aborted') return 'aborted'
      if (vis.status === 'disabled') return 'disabled'
      if (vis.status === 'failed') {
        if (opts.postMutationLabel) {
          subjectError.value = `${opts.postMutationLabel}，但最新摘要或记录列表暂时读取失败，已隐藏旧结论。请重试读取（不会重复提交刚才的操作）。`
        }
        return 'failed'
      }
    }

    if (!isSubjectReadValid(commitCtx)) {
      return 'aborted'
    }

    const seenCursors = new Set<string>()
    for (
      let pageIndex = 0;
      pageIndex < MAX_TARGET_LOOKUP_PAGES && cursor && loadedItems.length < minLoadedCount;
      pageIndex += 1
    ) {
      if (seenCursors.has(cursor)) break
      seenCursors.add(cursor)
      const nextPage = await fetchQuestionProfileEvidence(subject, {
        cursor,
        limit: 30,
        signal: controller.signal,
      })
      if (!isSubjectReadValid(scopeCtx)) {
        return 'aborted'
      }
      const nextRows = nextPage.items || []
      const nextPageCursor = nextPage.next_cursor ?? null
      if (nextRows.length === 0 && !nextPageCursor) {
        const vis = await verifySubjectVisibility(subject, {
          opEpoch,
          opGen,
          opUserId,
          viewEpoch,
          stillActive: () => subEpoch === subjectReadEpoch,
        })
        if (vis.status === 'aborted') return 'aborted'
        if (vis.status === 'disabled') return 'disabled'
        if (vis.status === 'failed') {
          if (opts.postMutationLabel) {
            subjectError.value = `${opts.postMutationLabel}，但最新摘要或记录列表暂时读取失败，已隐藏旧结论。请重试读取（不会重复提交刚才的操作）。`
          }
          return 'failed'
        }
        if (!isSubjectReadValid(commitCtx)) {
          return 'aborted'
        }
        cursor = null
        break
      }
      if (!isSubjectReadValid(commitCtx)) {
        return 'aborted'
      }
      const existingIds = new Set(loadedItems.map((item) => item.id))
      for (const row of nextRows) {
        if (!existingIds.has(row.id)) {
          loadedItems.push(row)
          existingIds.add(row.id)
        }
      }
      cursor = nextPageCursor
    }

    if (!isSubjectReadValid(commitCtx)) {
      return 'aborted'
    }
    summary.value = summaryData
    evidenceItems.value = loadedItems
    nextCursor.value = cursor
    subjectError.value = ''
    postMutationNotice.value = ''
    showAllObservations.value = false
    return 'ok'
  } catch (error) {
    if (
      !isSubjectReadValid({ ...scopeCtx, requireReadable: false })
      || controller.signal.aborted
    ) {
      return 'aborted'
    }
    const status = extractHttpStatus(error)
    if (status === 403 || status === 404) {
      const synced = await syncDisabledStateAfterRead(opEpoch, opGen, opUserId, subject, viewEpoch)
      if (synced === 'aborted') return 'aborted'
      if (synced === 'failed') return 'failed'
      return synced === 'temporarily_unreadable' ? 'unreadable' : 'disabled'
    }
    if (opts.isOperationActive && !opts.isOperationActive()) {
      return 'aborted'
    }
    summary.value = null
    evidenceItems.value = []
    nextCursor.value = null
    invalidateOpenItemDialogs('prefs_failed')
    subjectError.value = opts.postMutationLabel
      ? `${opts.postMutationLabel}，但最新摘要或记录列表暂时读取失败，已隐藏旧结论。请重试读取（不会重复提交刚才的操作）。`
      : '当前学科的提问记录加载失败，请稍后重试。'
    return 'failed'
  } finally {
    if (showLoading && isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch) && subEpoch === subjectReadEpoch) {
      loadingSubject.value = false
    }
    if (subjectController === controller) {
      subjectController = null
    }
  }
}

async function loadSubjectData(
  subject: string,
  opts: { epoch?: number; minLoadedCount?: number; postMutationLabel?: string } = {},
): Promise<boolean> {
  return (await fetchSubjectRange(subject, opts)) === 'ok'
}

async function retryLoadSubjectData() {
  if (loadingSubject.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const subEpoch = subjectReadEpoch
  loadingSubject.value = true
  let vis: VisibilityCheckResult
  try {
    vis = await verifySubjectVisibility(subject, {
      opEpoch,
      opGen,
      opUserId,
      viewEpoch,
      stillActive: () => subEpoch === subjectReadEpoch,
    })
  } finally {
    if (isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch) && subEpoch === subjectReadEpoch) {
      loadingSubject.value = false
    }
  }
  if (vis.status !== 'visible') return
  await loadSubjectData(subject, {
    epoch: opEpoch,
    minLoadedCount: lastReloadTargetCount.value,
    postMutationLabel: postMutationNotice.value || undefined,
  })
}

async function reloadSubjectAfterMutation(
  subject: string,
  previousLoadedCount: number,
  writeSuccessLabel: string,
  opEpoch: number,
  opGen: string,
  opUserId: number | undefined,
) {
  if (!isSameSubjectContext(opEpoch, opGen, opUserId, subject)) {
    return
  }
  invalidateSubjectReads()
  summary.value = null
  evidenceItems.value = []
  nextCursor.value = null
  lastReloadTargetCount.value = Math.max(0, previousLoadedCount)
  postMutationNotice.value = writeSuccessLabel
  await fetchSubjectRange(subject, {
    epoch: opEpoch,
    minLoadedCount: lastReloadTargetCount.value,
    postMutationLabel: writeSuccessLabel,
  })
}

async function selectSubject(subject: string) {
  if (subject === activeSubject.value) return
  subjectViewEpoch += 1
  closeSubjectScopedDialogs()
  activeSubject.value = subject
  invalidateSubjectReads()
  summary.value = null
  evidenceItems.value = []
  nextCursor.value = null
  subjectError.value = ''
  postMutationNotice.value = ''
  lastReloadTargetCount.value = 10
  if (preferences.value?.pilot_available && preferences.value?.record_enabled) {
    await loadSubjectData(subject)
  }
}

async function loadMoreEvidence() {
  const cursor = nextCursor.value
  if (!cursor || loadingMoreEvidence.value) return
  if (!preferences.value?.pilot_available || !preferences.value?.record_enabled) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const viewEpoch = subjectViewEpoch
  const subEpoch = subjectReadEpoch
  const targetSubject = activeSubject.value
  const readCtx: SubjectReadContext = {
    opEpoch,
    opGen,
    opUserId,
    subject: targetSubject,
    viewEpoch,
    subEpoch,
  }
  paginationController?.abort()
  const controller = new AbortController()
  paginationController = controller
  loadingMoreEvidence.value = true
  try {
    const page = await fetchQuestionProfileEvidence(targetSubject, {
      cursor,
      limit: 10,
      signal: controller.signal,
    })
    if (!isSubjectReadValid(readCtx)) {
      return
    }
    const rows = page.items || []
    const nextPageCursor = page.next_cursor ?? null
    if (rows.length === 0 && !nextPageCursor) {
      const vis = await verifySubjectVisibility(targetSubject, {
        opEpoch,
        opGen,
        opUserId,
        viewEpoch,
        stillActive: () => subEpoch === subjectReadEpoch,
      })
      if (vis.status === 'aborted' || vis.status === 'disabled') {
        return
      }
      if (vis.status === 'failed') {
        ElMessage.error('暂时无法确认当前提问记录权限，已隐藏旧摘要与记录，请稍后重试')
        return
      }
      if (!isSubjectReadValid(readCtx)) {
        return
      }
      nextCursor.value = null
      return
    }
    if (!isSubjectReadValid(readCtx)) {
      return
    }
    const existingIds = new Set(evidenceItems.value.map((item) => item.id))
    const appended = rows.filter((item) => !existingIds.has(item.id))
    evidenceItems.value = [...evidenceItems.value, ...appended]
    nextCursor.value = nextPageCursor
  } catch (error) {
    if (
      !isSubjectReadValid({ ...readCtx, requireReadable: false })
      || controller.signal.aborted
    ) {
      return
    }
    const status = extractHttpStatus(error)
    if (status === 403 || status === 404) {
      await syncDisabledStateAfterRead(opEpoch, opGen, opUserId, targetSubject, viewEpoch)
      return
    }
    ElMessage.error(extractApiMessage(error, '加载更多记录失败，请稍后重试'))
  } finally {
    if (isSameSubjectContext(opEpoch, opGen, opUserId, targetSubject, viewEpoch) && subEpoch === subjectReadEpoch) {
      loadingMoreEvidence.value = false
    }
    if (paginationController === controller) {
      paginationController = null
    }
  }
}

async function enableRecording(options: { aiEnabled?: boolean } = {}) {
  if (!preferences.value || !preferences.value.pilot_available || !canEnableRecord.value || savingPreference.value) {
    return
  }
  const nextAiEnabled = Boolean(options.aiEnabled ?? optInAiEnabled.value)
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  savingPreference.value = true
  settingsConflictError.value = ''
  try {
    const updated = await updateQuestionProfilePreferences(
      {
        record_enabled: true,
        ai_enabled: nextAiEnabled,
        teacher_share_enabled: false,
        history_enabled: false,
        notice_version: QUESTION_PROFILE_NOTICE_VERSION,
      },
      currentPrefTag.value,
    )
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    optInAiEnabled.value = false
    preferences.value = updated
    available.value = shouldShowQuestionProfileCard(updated)
    statusAnnouncement.value = updated.ai_enabled
      ? '已开启我的提问记录，并允许学校 AI 分析新文字提问（不占答疑次数）。'
      : '已开启我的提问记录（只用校内规则判断），仅记录开启后完成的合规新提问。'
    ElMessage.success(updated.ai_enabled ? '已开启提问记录与学校 AI 分析' : '已开启我的提问记录')
    const subjects = resolveAvailableSubjects(updated)
    if (subjects.length && !subjects.includes(activeSubject.value)) {
      subjectViewEpoch += 1
      activeSubject.value = subjects[0]
    }
    if (updated.pilot_available && updated.record_enabled && subjects.includes(activeSubject.value)) {
      await loadSubjectData(activeSubject.value, { epoch: opEpoch })
    } else {
      clearLocalProfileView()
    }
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    const status = extractHttpStatus(error)
    if (status === 409) {
      settingsConflictError.value = '你的设置在别处已更新或试点状态已变化，请先刷新最新状态后再操作。'
      ElMessage.warning('设置版本或试点状态已更新，请刷新后再试')
    } else {
      ElMessage.error(extractApiMessage(error, '暂时无法开启提问记录，请稍后重试'))
    }
  } finally {
    if (opEpoch === requestEpoch) {
      savingPreference.value = false
    }
  }
}

async function setAiAnalysisEnabled(nextEnabled: boolean) {
  if (!preferences.value || !preferences.value.record_enabled || savingPreference.value) {
    return
  }
  if (nextEnabled && (!preferences.value.pilot_available || !canEnableRecord.value)) {
    return
  }
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  savingPreference.value = true
  settingsConflictError.value = ''
  try {
    const updated = await updateQuestionProfilePreferences(
      {
        record_enabled: true,
        ai_enabled: nextEnabled,
        teacher_share_enabled: false,
        history_enabled: false,
        notice_version: QUESTION_PROFILE_NOTICE_VERSION,
      },
      currentPrefTag.value,
    )
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    preferences.value = updated
    available.value = shouldShowQuestionProfileCard(updated)
    clearLocalProfileView()
    if (updated.ai_enabled) {
      statusAnnouncement.value = '已开启学校 AI 分析，画像将从现在起重新积累，旧摘要和相关反馈不再显示。'
      ElMessage.success('已开启学校 AI 分析，画像将从现在起重新积累')
    } else {
      statusAnnouncement.value = '已关闭学校 AI 分析，后续不再外发，画像将从现在起重新积累，原答疑对话保留。'
      ElMessage.success('已关闭学校 AI 分析，后续不再外发，画像将从现在起重新积累')
    }
    const subjects = resolveAvailableSubjects(updated)
    if (subjects.length && !subjects.includes(activeSubject.value)) {
      subjectViewEpoch += 1
      activeSubject.value = subjects[0]
    }
    if (updated.pilot_available && updated.record_enabled && subjects.includes(activeSubject.value)) {
      await loadSubjectData(activeSubject.value, { epoch: opEpoch })
    }
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    const status = extractHttpStatus(error)
    if (status === 409 || status === 428) {
      settingsConflictError.value = '你的设置在别处已更新或试点状态已变化，请先刷新最新状态后再操作。'
      ElMessage.warning('设置版本已更新，请刷新后再试')
    } else {
      ElMessage.error(extractApiMessage(error, '更新学校 AI 分析设置失败，请稍后重试'))
    }
  } finally {
    if (opEpoch === requestEpoch) {
      savingPreference.value = false
    }
  }
}

function isObservationFeedbackBusy(observationId?: string): boolean {
  return Boolean(observationId && feedbackPendingIds.value.has(observationId))
}

async function submitObservationFeedback(
  obs: QuestionProfileObservation,
  clicked: 'accurate' | 'inaccurate',
) {
  const observationId = obs.observation_id?.trim()
  if (!observationId || feedbackPendingIds.value.has(observationId)) return
  if (!preferences.value?.pilot_available || !preferences.value?.record_enabled) return

  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const subEpoch = subjectReadEpoch
  const readCtx: SubjectReadContext = { opEpoch, opGen, opUserId, subject, viewEpoch, subEpoch }
  const nextRating = toggleFeedbackRating(obs.rating, clicked)

  const controller = new AbortController()
  feedbackControllers.get(observationId)?.abort()
  feedbackControllers.set(observationId, controller)
  const nextPending = new Set(feedbackPendingIds.value)
  nextPending.add(observationId)
  feedbackPendingIds.value = nextPending
  if (feedbackErrors.value[observationId]) {
    const nextErrors = { ...feedbackErrors.value }
    delete nextErrors[observationId]
    feedbackErrors.value = nextErrors
  }

  try {
    const result = await submitQuestionProfileFeedback(
      { subject, observation_id: observationId, rating: nextRating },
      { ifMatchRevision: obs.feedback_revision ?? 0, signal: controller.signal },
    )
    if (!isSubjectReadValid(readCtx) || controller.signal.aborted) {
      return
    }
    if (summary.value) {
      summary.value = {
        ...summary.value,
        observations: summary.value.observations.map((item) => (
          item.observation_id === result.observation_id
            ? { ...item, rating: result.rating, feedback_revision: result.feedback_revision }
            : item
        )),
      }
    }
    if (result.rating === 'accurate') {
      statusAnnouncement.value = '已标记这条评价为「准」。'
    } else if (result.rating === 'inaccurate') {
      statusAnnouncement.value = '已标记这条评价为「不准」。'
    } else {
      statusAnnouncement.value = '已撤销这条评价的反馈。'
    }
  } catch (error) {
    if (!isSubjectReadValid({ ...readCtx, requireReadable: false }) || controller.signal.aborted) {
      return
    }
    const status = extractHttpStatus(error)
    if (status === 409) {
      feedbackErrors.value = {
        ...feedbackErrors.value,
        [observationId]: {
          message: '画像内容已更新，这条评价已过期。',
          stale: true,
        },
      }
      statusAnnouncement.value = '画像内容已更新，请刷新画像后再评价。'
    } else if (status === 403 || status === 404) {
      await syncDisabledStateAfterRead(opEpoch, opGen, opUserId, subject, viewEpoch)
    } else {
      feedbackErrors.value = {
        ...feedbackErrors.value,
        [observationId]: {
          message: extractApiMessage(error, '反馈保存失败，请稍后重试。'),
          stale: false,
        },
      }
      statusAnnouncement.value = '反馈保存失败，请稍后重试。'
    }
  } finally {
    if (feedbackControllers.get(observationId) === controller) {
      feedbackControllers.delete(observationId)
    }
    if (isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch) && subEpoch === subjectReadEpoch) {
      const afterPending = new Set(feedbackPendingIds.value)
      afterPending.delete(observationId)
      feedbackPendingIds.value = afterPending
    }
  }
}

function requestPauseRecording() {
  if (!preferences.value) return
  pauseStepDone.value = false
  pauseDeleteError.value = ''
  pauseDeleteNeedsRefresh.value = false
  pauseDialogOpen.value = true
}

async function refreshPauseDeleteState() {
  if (pauseProcessing.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  pauseProcessing.value = true
  try {
    const refreshed = await fetchQuestionProfilePreferences()
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    preferences.value = refreshed
    available.value = shouldShowQuestionProfileCard(refreshed)
    pauseDeleteError.value = ''
    pauseDeleteNeedsRefresh.value = false
    ElMessage.info('已同步最新偏好版本，可继续重试删除全部记录')
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    pauseDeleteError.value = extractApiMessage(error, '刷新最新偏好失败，请稍后重试。')
    pauseDeleteNeedsRefresh.value = true
  } finally {
    if (opEpoch === requestEpoch) {
      pauseProcessing.value = false
    }
  }
}

async function confirmPauseRecording(alsoDeleteAll: boolean) {
  if (!preferences.value || pauseProcessing.value) return
  if (pauseStepDone.value && pauseDeleteNeedsRefresh.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  pauseProcessing.value = true
  settingsConflictError.value = ''
  pauseDeleteError.value = ''

  try {
    let activePrefs = preferences.value
    if (!pauseStepDone.value && activePrefs.record_enabled) {
      const updated = await updateQuestionProfilePreferences(
        {
          record_enabled: false,
          ai_enabled: false,
          teacher_share_enabled: false,
          history_enabled: false,
        },
        currentPrefTag.value,
      )
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      optInAiEnabled.value = false
      preferences.value = updated
      activePrefs = updated
      clearLocalProfileView()
      pauseStepDone.value = true
    }

    if (!alsoDeleteAll) {
      ElMessage.success('已暂停保存提问记录')
      statusAnnouncement.value = '已暂停保存提问记录，后续新答疑不再记录。'
      pauseDialogOpen.value = false
      settingsDialogOpen.value = false
      return
    }

    try {
      const nextTag = resolveRevisionTag(activePrefs.etag, activePrefs.revision)
      await deleteAllQuestionProfileEvidence(nextTag, activePrefs.generation)
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      clearLocalProfileView()
      const refreshed = await fetchQuestionProfilePreferences()
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      preferences.value = refreshed
      available.value = shouldShowQuestionProfileCard(refreshed)
      ElMessage.success('已暂停保存并删除全部提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已暂停保存并删除全部提问记录。'
      pauseDialogOpen.value = false
      settingsDialogOpen.value = false
      pauseStepDone.value = false
    } catch (deleteErr) {
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      const status = extractHttpStatus(deleteErr)
      if (status === 409 || status === 428) {
        pauseDeleteNeedsRefresh.value = true
        pauseDeleteError.value = '已暂停保存新的提问记录，但删除已有记录时偏好版本已变化。请先刷新最新状态后再重试删除。'
      } else {
        pauseDeleteNeedsRefresh.value = false
        pauseDeleteError.value = `已暂停保存新的提问记录，但删除已有记录暂未完成（${extractApiMessage(deleteErr, '请稍后重试')}）。`
      }
      statusAnnouncement.value = '已暂停保存提问记录，删除已有记录暂未完成。'
    }
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    const status = extractHttpStatus(error)
    if (status === 409 || status === 428) {
      pauseDeleteNeedsRefresh.value = true
      pauseDeleteError.value = '设置版本已变化，暂停操作未生效。请先刷新最新状态后再试。'
      settingsConflictError.value = '设置版本已变化，请先刷新后再提交。'
    } else {
      pauseDeleteError.value = extractApiMessage(error, '暂停操作未能完成，请稍后重试。')
    }
  } finally {
    if (opEpoch === requestEpoch) {
      pauseProcessing.value = false
    }
  }
}

function handleRecordSwitchChange(nextValue: boolean | string | number) {
  if (nextValue === true) {
    void enableRecording({ aiEnabled: false })
  } else {
    requestPauseRecording()
  }
}

function handleAiSwitchChange(nextValue: boolean | string | number) {
  void setAiAnalysisEnabled(nextValue === true)
}

function locateConversation(item: QuestionProfileEvidenceItem) {
  if (!item.conversation_id || !auth.user?.id) return
  saveGrowthReturnState({
    ownerId: auth.user.id,
    scrollY: typeof window !== 'undefined' ? window.scrollY : 0,
    subject: activeSubject.value,
    expandedEvidenceId: item.id,
  })
  const query: Record<string, string> = {
    conversation_id: String(item.conversation_id),
    source: 'question_profile',
    subject: activeSubject.value,
  }
  if (item.user_message_id) {
    query.message_id = String(item.user_message_id)
  }
  void router.push({ path: '/student', query })
}

function openCorrectionDialog(item: QuestionProfileEvidenceItem) {
  correctionDialogEpoch += 1
  correctionTarget.value = { id: item.id, etag: resolveRevisionTag(item.etag, item.revision) }
  const currentCode = item.correction_code
  const validExisting = QUESTION_PROFILE_CORRECTION_OPTIONS.find((opt) => opt.code === currentCode)
  selectedCorrectionCode.value = validExisting ? validExisting.code : 'wrong_source'
  correctionSubmitting.value = false
  correctionRefreshing.value = false
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  correctionMissingTarget.value = false
  correctionDialogOpen.value = true
}

type TargetLookupResult =
  | { status: 'found'; item: QuestionProfileEvidenceItem }
  | { status: 'deleted' }
  | { status: 'disabled'; reason: 'pilot_disabled' | 'recording_paused' }
  | { status: 'unreadable' }
  | { status: 'refresh_failed' }
  | { status: 'unconfirmed' }
  | { status: 'aborted' }

async function findLatestEvidenceItemById(
  targetId: number,
  subject: string,
  ctx: {
    opEpoch: number
    opGen: string
    opUserId: number | undefined
    viewEpoch: number
    stillOpen: () => boolean
  },
): Promise<TargetLookupResult> {
  const startSubEpoch = subjectReadEpoch
  // Check current preferences first so disabled pilot or revoked access is never misreported as deleted.
  const initialVis = await verifySubjectVisibility(subject, {
    opEpoch: ctx.opEpoch,
    opGen: ctx.opGen,
    opUserId: ctx.opUserId,
    viewEpoch: ctx.viewEpoch,
    stillActive: () => startSubEpoch === subjectReadEpoch,
  })
  if (initialVis.status === 'aborted' || !ctx.stillOpen()) return { status: 'aborted' }
  if (initialVis.status === 'disabled') return { status: 'disabled', reason: initialVis.reason }
  if (initialVis.status === 'failed') return { status: 'refresh_failed' }

  const page1Status = await fetchSubjectRange(subject, {
    epoch: ctx.opEpoch,
    showLoading: false,
    isOperationActive: ctx.stillOpen,
  })
  if (!isSameSubjectContext(ctx.opEpoch, ctx.opGen, ctx.opUserId, subject, ctx.viewEpoch) || !ctx.stillOpen()) {
    return { status: 'aborted' }
  }
  if (page1Status === 'unreadable') {
    return { status: 'unreadable' }
  }
  if (page1Status === 'disabled') {
    const reason = classifyReadDenialReason(preferences.value, subject)
    return reason === 'temporarily_unreadable'
      ? { status: 'unreadable' }
      : { status: 'disabled', reason }
  }
  if (page1Status === 'aborted') {
    return { status: 'aborted' }
  }
  if (page1Status === 'failed') {
    return { status: 'refresh_failed' }
  }
  const subEpoch = subjectReadEpoch
  const scopeCtx: SubjectReadContext = {
    opEpoch: ctx.opEpoch,
    opGen: ctx.opGen,
    opUserId: ctx.opUserId,
    subject,
    viewEpoch: ctx.viewEpoch,
    subEpoch,
  }
  const commitCtx: SubjectReadContext = { ...scopeCtx, isOperationActive: ctx.stillOpen }
  if (!isSubjectReadValid(commitCtx)) {
    return { status: 'aborted' }
  }
  const page1Hit = evidenceItems.value.find((item) => item.id === targetId)
  if (page1Hit) {
    return { status: 'found', item: page1Hit }
  }
  if (!nextCursor.value) {
    const endVis = await verifySubjectVisibility(subject, {
      opEpoch: ctx.opEpoch,
      opGen: ctx.opGen,
      opUserId: ctx.opUserId,
      viewEpoch: ctx.viewEpoch,
      stillActive: () => subEpoch === subjectReadEpoch,
    })
    if (endVis.status === 'aborted' || !ctx.stillOpen()) return { status: 'aborted' }
    if (endVis.status === 'disabled') return { status: 'disabled', reason: endVis.reason }
    if (endVis.status === 'failed') return { status: 'refresh_failed' }
    return { status: 'deleted' }
  }

  const seenCursors = new Set<string>()
  paginationController?.abort()
  const controller = new AbortController()
  paginationController = controller

  try {
    let cursor: string | null = nextCursor.value
    for (let pageIndex = 0; pageIndex < MAX_TARGET_LOOKUP_PAGES && cursor; pageIndex += 1) {
      if (seenCursors.has(cursor)) {
        return { status: 'unconfirmed' }
      }
      seenCursors.add(cursor)
      const page = await fetchQuestionProfileEvidence(subject, {
        cursor,
        limit: 30,
        signal: controller.signal,
      })
      if (!isSubjectReadValid(scopeCtx)) {
        return { status: 'aborted' }
      }
      const rows = page.items || []
      const nextPageCursor = page.next_cursor ?? null

      // Empty tail may indicate mid-pagination pilot disable or permission revocation (HTTP 200 []).
      // Run protective visibility check even if the dialog closed mid-flight, without altering cursor when visible.
      if (rows.length === 0 && !nextPageCursor) {
        const endVis = await verifySubjectVisibility(subject, {
          opEpoch: ctx.opEpoch,
          opGen: ctx.opGen,
          opUserId: ctx.opUserId,
          viewEpoch: ctx.viewEpoch,
          stillActive: () => subEpoch === subjectReadEpoch,
        })
        if (endVis.status === 'aborted' || !ctx.stillOpen()) return { status: 'aborted' }
        if (endVis.status === 'disabled') return { status: 'disabled', reason: endVis.reason }
        if (endVis.status === 'failed') return { status: 'refresh_failed' }
        if (!isSubjectReadValid(commitCtx)) return { status: 'aborted' }
        nextCursor.value = null
        return { status: 'deleted' }
      }

      // If the dialog was closed or superseded by a newer open, never merge non-empty rows or alter cursor.
      if (!isSubjectReadValid(commitCtx)) {
        return { status: 'aborted' }
      }

      const existingIds = new Set(evidenceItems.value.map((item) => item.id))
      const appended = rows.filter((item) => !existingIds.has(item.id))

      if (appended.length) {
        evidenceItems.value = [...evidenceItems.value, ...appended]
      }
      const hit = evidenceItems.value.find((item) => item.id === targetId)
      if (hit) {
        nextCursor.value = nextPageCursor
        return { status: 'found', item: hit }
      }

      if (!nextPageCursor) {
        const endVis = await verifySubjectVisibility(subject, {
          opEpoch: ctx.opEpoch,
          opGen: ctx.opGen,
          opUserId: ctx.opUserId,
          viewEpoch: ctx.viewEpoch,
          stillActive: () => subEpoch === subjectReadEpoch,
        })
        if (endVis.status === 'aborted' || !ctx.stillOpen()) return { status: 'aborted' }
        if (endVis.status === 'disabled') return { status: 'disabled', reason: endVis.reason }
        if (endVis.status === 'failed') return { status: 'refresh_failed' }
        if (!isSubjectReadValid(commitCtx)) return { status: 'aborted' }
        nextCursor.value = null
        return { status: 'deleted' }
      }

      cursor = nextPageCursor
      nextCursor.value = cursor
    }
    return { status: 'unconfirmed' }
  } catch (error) {
    if (
      !isSubjectReadValid({ ...scopeCtx, requireReadable: false })
      || controller.signal.aborted
    ) {
      return { status: 'aborted' }
    }
    const status = extractHttpStatus(error)
    if (status === 403 || status === 404) {
      const synced = await syncDisabledStateAfterRead(ctx.opEpoch, ctx.opGen, ctx.opUserId, subject, ctx.viewEpoch)
      if (synced === 'aborted' || !ctx.stillOpen()) return { status: 'aborted' }
      if (synced === 'failed') return { status: 'refresh_failed' }
      if (synced === 'temporarily_unreadable') return { status: 'unreadable' }
      return { status: 'disabled', reason: synced }
    }
    if (!ctx.stillOpen()) {
      return { status: 'aborted' }
    }
    return { status: 'refresh_failed' }
  } finally {
    if (paginationController === controller) {
      paginationController = null
    }
  }
}

async function refreshCorrectionTarget() {
  const target = correctionTarget.value
  if (!target || correctionSubmitting.value || correctionRefreshing.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const dialogEpoch = correctionDialogEpoch
  correctionRefreshing.value = true
  try {
    const result = await findLatestEvidenceItemById(target.id, subject, {
      opEpoch,
      opGen,
      opUserId,
      viewEpoch,
      stillOpen: () => correctionDialogOpen.value
        && correctionDialogEpoch === dialogEpoch
        && correctionTarget.value?.id === target.id,
    })
    if (result.status === 'aborted') return
    if (result.status === 'disabled') {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = formatItemDialogReadError('correction', result.reason)
      correctionNeedsRefresh.value = true
      return
    }
    if (result.status === 'unreadable') {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = formatItemDialogReadError('correction', 'temporarily_unreadable')
      correctionNeedsRefresh.value = true
      return
    }
    if (result.status === 'refresh_failed') {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = formatItemDialogReadError('correction', 'prefs_failed')
      correctionNeedsRefresh.value = true
      return
    }
    if (result.status === 'unconfirmed') {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = '记录数量较多或翻页状态异常，暂未能确认这条记录的最新版本。你的选择已保留，请稍后重试刷新或关闭后翻页核对。'
      correctionNeedsRefresh.value = true
      return
    }
    if (result.status === 'deleted') {
      correctionTarget.value = null
      correctionMissingTarget.value = true
      correctionNeedsRefresh.value = false
      correctionError.value = '已核对全部记录，这条记录已被删除或不再有效，无法继续更正。'
      return
    }
    correctionTarget.value = { id: result.item.id, etag: resolveRevisionTag(result.item.etag, result.item.revision) }
    correctionMissingTarget.value = false
    correctionError.value = ''
    correctionNeedsRefresh.value = false
    ElMessage.info('已同步最新版本，可继续提交你的更正')
  } finally {
    if (opEpoch === requestEpoch && subjectViewEpoch === viewEpoch && correctionDialogEpoch === dialogEpoch) {
      correctionRefreshing.value = false
    }
  }
}

async function submitCorrection() {
  const target = correctionTarget.value
  if (!target?.etag || correctionSubmitting.value || correctionRefreshing.value || correctionNeedsRefresh.value || correctionMissingTarget.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const dialogEpoch = correctionDialogEpoch
  const previousCount = evidenceItems.value.length
  correctionSubmitting.value = true
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  const tag = target.etag
  try {
    await patchQuestionProfileEvidence(
      target.id,
      { action: 'correct', reason_code: selectedCorrectionCode.value },
      tag,
    )
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    if (subjectViewEpoch === viewEpoch && correctionDialogEpoch === dialogEpoch && correctionTarget.value?.id === target.id) {
      correctionDialogOpen.value = false
      correctionTarget.value = null
    }
    if (activeSubject.value !== subject) {
      ElMessage.success(`已保存「${subject}」的更正，切回该学科时会加载最新记录`)
      return
    }
    ElMessage.success('已保存你的更正，正在按最新权限重新核对记录与总结')
    statusAnnouncement.value = '已保存更正并更新近期总结。'
    const reloadCount = Math.max(previousCount, evidenceItems.value.length)
    await reloadSubjectAfterMutation(subject, reloadCount, '更正已保存', opEpoch, opGen, opUserId)
  } catch (error) {
    if (!isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch) || correctionDialogEpoch !== dialogEpoch) return
    const status = extractHttpStatus(error)
    if (status === 409) {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = '这条记录的版本已变化。你的选择仍保留在这里，请先刷新最新版本再提交。'
      correctionNeedsRefresh.value = true
    } else if (status === 400 || status === 422 || status === 428) {
      correctionTarget.value = { id: target.id, etag: null }
      correctionError.value = `${extractApiMessage(error, '当前更正暂未生效')}。你的选择已保留，请刷新后核对。`
      correctionNeedsRefresh.value = true
    } else {
      correctionError.value = extractApiMessage(error, '提交更正失败，你的选择已保留，请稍后重试。')
    }
  } finally {
    if (opEpoch === requestEpoch && subjectViewEpoch === viewEpoch && correctionDialogEpoch === dialogEpoch) {
      correctionSubmitting.value = false
    }
  }
}

async function undoCorrection(item: QuestionProfileEvidenceItem) {
  if (undoingEvidenceIds.value.has(item.id)) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const previousCount = evidenceItems.value.length
  const nextSet = new Set(undoingEvidenceIds.value)
  nextSet.add(item.id)
  undoingEvidenceIds.value = nextSet
  try {
    const tag = resolveRevisionTag(item.etag, item.revision)
    await patchQuestionProfileEvidence(
      item.id,
      { action: 'undo_correction' },
      tag,
    )
    if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
    if (activeSubject.value !== subject) {
      ElMessage.success(`已撤销「${subject}」的更正，切回该学科时会加载最新记录`)
      return
    }
    ElMessage.success('已撤销刚才的更正，正在刷新关联记录与总结')
    statusAnnouncement.value = '已撤销更正并恢复有效记录。'
    const reloadCount = Math.max(previousCount, evidenceItems.value.length)
    await reloadSubjectAfterMutation(subject, reloadCount, '已撤销更正', opEpoch, opGen, opUserId)
  } catch (error) {
    if (!isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch)) return
    const status = extractHttpStatus(error)
    if (status === 409) {
      ElMessage.warning('记录版本已更新，请刷新后再试撤销')
    } else {
      ElMessage.error(extractApiMessage(error, '撤销更正失败，请稍后重试'))
    }
  } finally {
    if (opEpoch === requestEpoch) {
      const afterSet = new Set(undoingEvidenceIds.value)
      afterSet.delete(item.id)
      undoingEvidenceIds.value = afterSet
    }
  }
}

function openDeleteDialog(mode: DeleteMode, item: QuestionProfileEvidenceItem | null = null) {
  deleteDialogEpoch += 1
  deleteMode.value = mode
  deleteTargetItem.value = item ? { id: item.id, etag: resolveRevisionTag(item.etag, item.revision) } : null
  deleteAllConfirmed.value = false
  deleteSubmitting.value = false
  deleteRefreshing.value = false
  deleteError.value = ''
  deleteNeedsRefresh.value = false
  deleteMissingTarget.value = false
  deleteDialogOpen.value = true
}

const deleteDialogTitle = computed(() => {
  if (deleteMode.value === 'item') return '删除这条提问记录'
  if (deleteMode.value === 'subject') return `删除「${activeSubject.value}」全部提问记录`
  return '删除我的全部提问记录'
})

async function refreshDeleteTarget() {
  if (deleteSubmitting.value || deleteRefreshing.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const dialogEpoch = deleteDialogEpoch
  const mode = deleteMode.value
  deleteRefreshing.value = true
  try {
    if (mode === 'item') {
      const targetId = deleteTargetItem.value?.id
      if (!targetId) {
        deleteMissingTarget.value = true
        deleteNeedsRefresh.value = false
        deleteError.value = '已核对全部记录，这条记录已被删除或不再有效。'
        return
      }
      const result = await findLatestEvidenceItemById(targetId, subject, {
        opEpoch,
        opGen,
        opUserId,
        viewEpoch,
        stillOpen: () => deleteDialogOpen.value
          && deleteDialogEpoch === dialogEpoch
          && deleteMode.value === 'item'
          && deleteTargetItem.value?.id === targetId,
      })
      if (result.status === 'aborted') return
      if (result.status === 'disabled') {
        deleteTargetItem.value = { id: targetId, etag: null }
        deleteError.value = formatItemDialogReadError('delete', result.reason)
        deleteNeedsRefresh.value = true
        return
      }
      if (result.status === 'unreadable') {
        deleteTargetItem.value = { id: targetId, etag: null }
        deleteError.value = formatItemDialogReadError('delete', 'temporarily_unreadable')
        deleteNeedsRefresh.value = true
        return
      }
      if (result.status === 'refresh_failed') {
        deleteTargetItem.value = { id: targetId, etag: null }
        deleteError.value = formatItemDialogReadError('delete', 'prefs_failed')
        deleteNeedsRefresh.value = true
        return
      }
      if (result.status === 'unconfirmed') {
        deleteTargetItem.value = { id: targetId, etag: null }
        deleteError.value = '记录数量较多或翻页状态异常，暂未能确认这条记录的最新版本。请稍后重试刷新或关闭后翻页核对。'
        deleteNeedsRefresh.value = true
        return
      }
      if (result.status === 'deleted') {
        deleteTargetItem.value = null
        deleteMissingTarget.value = true
        deleteNeedsRefresh.value = false
        deleteError.value = '已核对全部记录，这条记录已被删除或不再有效。'
        return
      }
      deleteTargetItem.value = { id: result.item.id, etag: resolveRevisionTag(result.item.etag, result.item.revision) }
      deleteMissingTarget.value = false
      deleteNeedsRefresh.value = false
      deleteError.value = ''
      ElMessage.info('已同步最新版本，可继续确认删除')
      return
    }
    try {
      const refreshed = await fetchQuestionProfilePreferences()
      if (!isSameAuthContext(opEpoch, opGen, opUserId) || deleteDialogEpoch !== dialogEpoch) return
      if (mode === 'subject' && !isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch)) return
      preferences.value = refreshed
      available.value = shouldShowQuestionProfileCard(refreshed)
      if (!refreshed.pilot_available || !refreshed.record_enabled) {
        clearLocalProfileView(classifyReadDenialReason(refreshed, activeSubject.value))
      }
      deleteNeedsRefresh.value = false
      deleteError.value = ''
      ElMessage.info('已同步最新偏好版本，可继续确认删除')
    } catch {
      if (!isSameAuthContext(opEpoch, opGen, opUserId) || deleteDialogEpoch !== dialogEpoch) return
      if (mode === 'subject' && !isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch)) return
      deleteError.value = '刷新最新状态失败，请稍后重试刷新。'
      deleteNeedsRefresh.value = true
    }
  } finally {
    if (opEpoch === requestEpoch && deleteDialogEpoch === dialogEpoch && (mode === 'all' || subjectViewEpoch === viewEpoch)) {
      deleteRefreshing.value = false
    }
  }
}

async function confirmDelete() {
  if (deleteSubmitting.value || deleteRefreshing.value || deleteNeedsRefresh.value || deleteMissingTarget.value) return
  if (deleteMode.value === 'item' && !deleteTargetItem.value?.etag) return
  if (deleteMode.value === 'all' && !deleteAllConfirmed.value) return
  const opEpoch = requestEpoch
  const opGen = generation()
  const opUserId = auth.user?.id
  const mode = deleteMode.value
  const subject = activeSubject.value
  const viewEpoch = subjectViewEpoch
  const dialogEpoch = deleteDialogEpoch
  const targetItem = deleteTargetItem.value
  deleteSubmitting.value = true
  deleteError.value = ''

  try {
    if (mode === 'item' && targetItem?.etag) {
      const previousCount = evidenceItems.value.length
      const tag = targetItem.etag
      await deleteQuestionProfileEvidenceItem(targetItem.id, tag)
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      if (subjectViewEpoch === viewEpoch && deleteDialogEpoch === dialogEpoch && deleteTargetItem.value?.id === targetItem.id) {
        deleteTargetItem.value = null
        deleteDialogOpen.value = false
      }
      if (activeSubject.value !== subject) {
        ElMessage.success(`已删除「${subject}」的该条提问记录（原答疑对话已保留）`)
        return
      }
      ElMessage.success('已删除该条提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已删除该条提问记录。'
      const reloadCount = Math.max(previousCount, evidenceItems.value.length)
      await reloadSubjectAfterMutation(subject, reloadCount, '该条记录已删除（原答疑对话已保留）', opEpoch, opGen, opUserId)
    } else if (mode === 'subject') {
      const nextEtag = await deleteQuestionProfileSubjectEvidence(subject, currentPrefTag.value)
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      if (preferences.value && nextEtag) {
        preferences.value = { ...preferences.value, etag: nextEtag }
      }
      if (subjectViewEpoch === viewEpoch && deleteDialogEpoch === dialogEpoch) {
        deleteDialogOpen.value = false
      }
      if (activeSubject.value !== subject) {
        ElMessage.success(`已删除「${subject}」提问记录（原答疑对话已保留）`)
        try {
          const refreshed = await fetchQuestionProfilePreferences()
          if (isSameAuthContext(opEpoch, opGen, opUserId)) {
            preferences.value = refreshed
            available.value = shouldShowQuestionProfileCard(refreshed)
            if (!refreshed.pilot_available || !refreshed.record_enabled) {
              clearLocalProfileView(classifyReadDenialReason(refreshed, activeSubject.value))
            }
          }
        } catch {
          // Keep current subject intact; next preference write will handle 409 refresh if needed.
        }
        return
      }
      clearLocalProfileView()
      ElMessage.success(`已删除「${subject}」提问记录（原答疑对话已保留）`)
      statusAnnouncement.value = `已删除${subject}提问记录。`
      await loadProfile()
    } else if (mode === 'all' && preferences.value) {
      const nextEtag = await deleteAllQuestionProfileEvidence(currentPrefTag.value, preferences.value.generation)
      if (!isSameAuthContext(opEpoch, opGen, opUserId)) return
      clearLocalProfileView()
      if (preferences.value && nextEtag) {
        preferences.value = { ...preferences.value, etag: nextEtag }
      }
      if (deleteDialogEpoch === dialogEpoch) {
        deleteDialogOpen.value = false
      }
      settingsDialogOpen.value = false
      ElMessage.success('已删除全部提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已删除全部提问记录。'
      await loadProfile()
    }
  } catch (error) {
    if (!isSameAuthContext(opEpoch, opGen, opUserId) || deleteDialogEpoch !== dialogEpoch) return
    if (mode !== 'all' && !isSameSubjectContext(opEpoch, opGen, opUserId, subject, viewEpoch)) return
    const status = extractHttpStatus(error)
    if (status === 409 || status === 428) {
      if (mode === 'item' && targetItem) {
        deleteTargetItem.value = { id: targetItem.id, etag: null }
      }
      deleteNeedsRefresh.value = true
      deleteError.value = '记录版本已变化，请先刷新最新状态后再删除。'
    } else {
      deleteError.value = extractApiMessage(error, '删除未能完成，请稍后重试。')
    }
  } finally {
    if (opEpoch === requestEpoch && deleteDialogEpoch === dialogEpoch && (mode === 'all' || subjectViewEpoch === viewEpoch)) {
      deleteSubmitting.value = false
    }
  }
}

function handleAuthBoundaryStorage(event: StorageEvent) {
  if (event.key === GENERATION_KEY || event.key === AUTH_BOUNDARY_KEY) {
    clearGrowthReturnState()
    resetAllState()
  }
}

function handleAuthBoundaryImmediate() {
  clearGrowthReturnState()
  resetAllState()
}

watch(
  () => [auth.user?.id, auth.user?.role, auth.accessToken] as const,
  ([userId, role, token], [prevUserId, prevRole, prevToken]) => {
    if (userId !== prevUserId || role !== prevRole || token !== prevToken) {
      clearGrowthReturnState()
      resetAllState()
      if (userId && role === 'student' && token) {
        void loadProfile({ preserveReturn: false })
      }
    }
  },
)

onMounted(() => {
  window.addEventListener('storage', handleAuthBoundaryStorage)
  window.addEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.addEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
  if (isStudent.value && auth.accessToken) {
    void loadProfile({ preserveReturn: true })
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('storage', handleAuthBoundaryStorage)
  window.removeEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.removeEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
  requestEpoch += 1
  abortInFlight()
})
</script>

<template>
  <section
    v-if="isStudent && (available || loadingPrefs)"
    class="panel qp-panel"
    aria-labelledby="qp-card-heading"
  >
    <p class="sr-only" role="status" aria-live="polite">{{ statusAnnouncement }}</p>

    <div class="panel-header panel-header--wrap qp-header">
      <div>
        <p class="eyebrow">Question Self-Check</p>
        <div class="qp-title-row">
          <h2 id="qp-card-heading">我的提问记录</h2>
          <span class="detail-chip qp-status-chip" :data-active="recordEnabled && pilotAvailable">
            {{ statusBadgeText }}
          </span>
          <span
            v-if="recordEnabled && pilotAvailable"
            class="detail-chip qp-mode-chip"
            :data-ai="aiEnabled"
          >
            {{ aiEnabled ? '学校 AI 分析已开' : '只用校内规则判断' }}
          </span>
          <span v-if="isLegacyNotice" class="detail-chip detail-chip--muted">
            旧版仅本人本地
          </span>
        </div>
      </div>
      <div class="qp-header-actions">
        <button
          v-if="!recordEnabled && canEnableRecord && !loadError"
          type="button"
          class="qp-primary-btn"
          :disabled="savingPreference || loadingPrefs"
          @click="enableRecording()"
        >
          {{ savingPreference ? '正在开启…' : '开启提问记录' }}
        </button>
        <button
          v-if="preferences"
          type="button"
          class="ghost-button qp-action-btn"
          @click="settingsDialogOpen = true"
        >
          隐私与开关设置
        </button>
      </div>
    </div>

    <div v-if="loadingPrefs && !preferences" class="qp-muted-box">
      正在检查提问记录状态…
    </div>

    <div v-else-if="loadError" class="qp-notice-box" role="alert">
      <p>{{ loadError }}</p>
      <button type="button" class="ghost-button qp-action-btn" @click="loadProfile()">重试加载</button>
    </div>

    <template v-else-if="preferences">
      <!-- Default-off or globally paused compact view -->
      <div v-if="!recordEnabled || !pilotAvailable" class="qp-compact-body">
        <p v-if="pilotAvailable" class="qp-trial-banner" role="note">
          {{ QUESTION_PROFILE_TRIAL_DISCLAIMER }} 欢迎反馈，也可随时关闭或删除记录。
        </p>
        <p class="panel-subcopy qp-copy">{{ summaryHeadlineCopy }}</p>
        <label v-if="!recordEnabled && canEnableRecord" class="qp-ai-optin">
          <input
            v-model="optInAiEnabled"
            type="checkbox"
            :disabled="savingPreference || loadingPrefs"
          />
          <span>
            <strong>允许学校 AI 分析新文字提问（可选，默认关闭）</strong>
            <small>勾选后，每次只分析一条符合条件的新文字提问（不占答疑次数），不发送历史记录、图片、附件、模板和身份信息。不勾选则只用校内规则判断；开启后可随时单独切换，切换后画像会从更改那一刻重新积累，旧摘要和相关反馈不再显示，原答疑对话保留。</small>
          </span>
        </label>
        <div v-if="!pilotAvailable || preferences.generation > 0" class="qp-compact-actions">
          <button
            v-if="recordEnabled && !pilotAvailable"
            type="button"
            class="ghost-button qp-action-btn"
            @click="requestPauseRecording"
          >
            关闭我的记录
          </button>
          <button
            type="button"
            class="ghost-button ghost-button--danger qp-action-btn"
            @click="openDeleteDialog('all')"
          >
            删除我的提问记录
          </button>
        </div>
      </div>

      <!-- Enabled self-check view -->
      <div v-else class="qp-active-body">
        <p class="qp-trial-banner" role="note">
          {{ QUESTION_PROFILE_TRIAL_DISCLAIMER }}
          <template v-if="isLegacyNotice">
            当前为旧版仅本人本地授权，未向管理员或学校 AI 开放；可随时关闭或删除记录。
          </template>
          <template v-else>
            欢迎反馈或随时关闭、删除记录；摘要仅本人和管理员可见，教师暂不可见，评价反馈不影响成绩。
          </template>
        </p>

        <div class="qp-subject-bar" role="tablist" aria-label="试点学科切换">
          <button
            v-for="subj in availableSubjects"
            :key="subj"
            type="button"
            role="tab"
            :aria-selected="activeSubject === subj"
            :class="['qp-subject-tab', { 'qp-subject-tab--active': activeSubject === subj }]"
            @click="selectSubject(subj)"
          >
            {{ subj }}
          </button>
        </div>

        <div v-if="loadingSubject" class="qp-muted-box">
          正在加载「{{ activeSubject }}」可核对记录…
        </div>

        <div v-else-if="subjectError" class="qp-notice-box" role="alert">
          <p>{{ subjectError }}</p>
          <button type="button" class="ghost-button qp-action-btn" @click="retryLoadSubjectData">
            {{ postMutationNotice ? '重试读取最新记录' : '重新加载' }}
          </button>
        </div>

        <template v-else>
          <!-- Summary area -->
          <div class="qp-summary-block">
            <p v-if="summaryHeadlineCopy" class="qp-copy">{{ summaryHeadlineCopy }}</p>

            <template v-if="summary?.status === 'ready' && visibleObservations.length">
              <p class="qp-window-meta">
                {{ windowMetaText }}
              </p>
              <div class="qp-observation-list">
                <article
                  v-for="(obs, idx) in visibleObservations"
                  :key="obs.observation_id || `${obs.action}-${idx}`"
                  class="qp-observation-card"
                >
                  <p class="qp-observation-text">{{ obs.description }}</p>
                  <div class="detail-chip-group qp-meta-chips">
                    <span class="detail-chip">{{ formatActionLabel(obs.action) }}</span>
                    <span class="detail-chip">{{ formatObservationCounts(obs).supportLabel }}</span>
                    <span class="detail-chip">{{ formatObservationCounts(obs).sourceLabel }}</span>
                    <span v-if="obs.after_hint === true" class="detail-chip qp-chip-hint">
                      提示后出现（非独立理解）
                    </span>
                  </div>
                  <p v-if="obs.comparison" class="qp-footnote">
                    {{ formatObservationComparison(obs) }}
                  </p>
                  <div
                    v-if="obs.observation_id"
                    class="qp-feedback-bar"
                    role="group"
                    :aria-label="`对「${formatActionLabel(obs.action)}」这条评价的准确性反馈`"
                  >
                    <span class="qp-feedback-label">这条判断</span>
                    <div class="qp-feedback-actions">
                      <button
                        type="button"
                        :class="['qp-feedback-btn', { 'qp-feedback-btn--active': obs.rating === 'accurate' }]"
                        :aria-pressed="obs.rating === 'accurate'"
                        :aria-busy="isObservationFeedbackBusy(obs.observation_id)"
                        :disabled="isObservationFeedbackBusy(obs.observation_id)"
                        @click="submitObservationFeedback(obs, 'accurate')"
                      >
                        {{ obs.rating === 'accurate' ? '✓ 准' : '准' }}
                      </button>
                      <button
                        type="button"
                        :class="['qp-feedback-btn', { 'qp-feedback-btn--active-warn': obs.rating === 'inaccurate' }]"
                        :aria-pressed="obs.rating === 'inaccurate'"
                        :aria-busy="isObservationFeedbackBusy(obs.observation_id)"
                        :disabled="isObservationFeedbackBusy(obs.observation_id)"
                        @click="submitObservationFeedback(obs, 'inaccurate')"
                      >
                        {{ obs.rating === 'inaccurate' ? '✓ 不准' : '不准' }}
                      </button>
                      <span
                        v-if="isObservationFeedbackBusy(obs.observation_id)"
                        class="qp-feedback-busy"
                        role="status"
                      >
                        保存中…
                      </span>
                    </div>
                  </div>
                  <div
                    v-if="obs.observation_id && feedbackErrors[obs.observation_id]"
                    class="qp-feedback-error"
                    role="alert"
                  >
                    <span>{{ feedbackErrors[obs.observation_id].message }}</span>
                    <button
                      v-if="feedbackErrors[obs.observation_id].stale"
                      type="button"
                      class="ghost-button qp-feedback-refresh-btn"
                      :disabled="loadingSubject"
                      @click="retryLoadSubjectData"
                    >
                      刷新画像
                    </button>
                  </div>
                </article>
              </div>
              <button
                v-if="hasHiddenObservations"
                type="button"
                class="ghost-button qp-action-btn"
                @click="showAllObservations = !showAllObservations"
              >
                {{ showAllObservations ? '只看两条典型观察' : `展开全部观察（共 ${summary.observations.length} 条）` }}
              </button>
            </template>

            <p v-if="summary?.coverage_truncated" class="qp-footnote">
              说明：近四周记录较多，当前摘要仅按近四周最近 120 条记录统计。
            </p>
            <p v-if="summary?.records_may_be_incomplete" class="qp-footnote">
              说明：部分记录可能因排队或重试限制未能生成，不影响你的正常答疑。
            </p>
          </div>

          <!-- Collapsible evidence list -->
          <div class="qp-evidence-section">
            <div class="qp-evidence-toolbar">
              <button
                type="button"
                class="ghost-button qp-action-btn"
                :aria-expanded="evidenceExpanded"
                aria-controls="qp-evidence-list"
                @click="evidenceExpanded = !evidenceExpanded"
              >
                {{ evidenceExpanded ? '收起逐条记录' : `展开核对逐条记录（${evidenceItems.length} 条）` }}
              </button>
              <button
                v-if="evidenceItems.length"
                type="button"
                class="ghost-button ghost-button--danger qp-action-btn"
                @click="openDeleteDialog('subject')"
              >
                删除「{{ activeSubject }}」记录
              </button>
            </div>

            <div v-if="evidenceExpanded" id="qp-evidence-list" class="qp-evidence-list">
              <p v-if="!evidenceItems.length" class="panel-subcopy">
                这个学科暂时没有可展开的逐条记录。
              </p>

              <article
                v-for="item in evidenceItems"
                :key="item.id"
                class="qp-evidence-card"
              >
                <header class="qp-evidence-head">
                  <div class="qp-evidence-title">
                    <strong>{{ item.task_label || '题目关系待确认' }}</strong>
                    <span class="qp-time">{{ formatCampusTime(item.occurred_at) }}</span>
                  </div>
                  <span class="detail-chip qp-state-chip">
                    <template v-if="item.correction_code">✓ 已更正</template>
                    <template v-else-if="!item.actions?.length">△ 证据不足已留空</template>
                    <template v-else>● 可核对</template>
                  </span>
                </header>

                <div v-if="item.actions?.length" class="detail-chip-group qp-meta-chips">
                  <span v-for="act in item.actions" :key="act" class="detail-chip">
                    {{ formatActionLabel(act) }}
                  </span>
                </div>
                <p v-else-if="!item.correction_code" class="qp-abstain-note">
                  本轮可核对动作较少或证据不足，已留空且不计入近期总结。
                </p>

                <div class="detail-chip-group qp-meta-chips">
                  <span class="detail-chip detail-chip--muted">来源：{{ formatSourceStatus(item.source_status) }}</span>
                  <span class="detail-chip detail-chip--muted">后续利用：{{ formatUptakeStatus(item.uptake_status) }}</span>
                </div>

                <p v-if="item.correction_code" class="qp-correction-note" role="status">
                  {{ formatCorrectionBadge(item.correction_code) }}
                </p>

                <div class="qp-evidence-actions">
                  <button
                    v-if="item.conversation_id"
                    :id="`qp-locate-${item.id}`"
                    type="button"
                    class="ghost-button qp-action-btn"
                    @click="locateConversation(item)"
                  >
                    定位原对话
                  </button>
                  <button
                    type="button"
                    class="ghost-button qp-action-btn"
                    @click="openCorrectionDialog(item)"
                  >
                    {{ item.correction_code ? '修改更正原因' : '纠正这条记录' }}
                  </button>
                  <button
                    v-if="item.correction_code"
                    type="button"
                    class="ghost-button qp-action-btn"
                    :disabled="undoingEvidenceIds.has(item.id)"
                    @click="undoCorrection(item)"
                  >
                    {{ undoingEvidenceIds.has(item.id) ? '正在撤销…' : '撤销更正' }}
                  </button>
                  <button
                    type="button"
                    class="ghost-button ghost-button--danger qp-action-btn"
                    @click="openDeleteDialog('item', item)"
                  >
                    删除这条
                  </button>
                </div>
              </article>

              <button
                v-if="hasMoreEvidence"
                type="button"
                class="ghost-button qp-action-btn"
                :disabled="loadingMoreEvidence"
                @click="loadMoreEvidence"
              >
                {{ loadingMoreEvidence ? '正在加载更多…' : '加载更多记录' }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </template>

    <!-- Privacy & Settings Dialog -->
    <el-dialog
      v-model="settingsDialogOpen"
      title="提问记录隐私与开关设置"
      width="min(92vw, 520px)"
      class="qp-dialog"
      align-center
      append-to-body
    >
      <div v-if="preferences" class="qp-dialog-stack">
        <p class="qp-trial-banner" role="note">
          {{ QUESTION_PROFILE_TRIAL_DISCLAIMER }} 欢迎反馈，也可随时在此关闭或删除记录。
        </p>

        <p v-if="settingsConflictError" class="qp-error-banner" role="alert">
          {{ settingsConflictError }}
          <button type="button" class="ghost-button qp-action-btn" @click="loadProfile()">刷新最新设置</button>
        </p>

        <div class="qp-setting-row">
          <div class="qp-setting-copy">
            <strong>保存提问记录</strong>
            <p>
              开启后按近 28 天物理、语文合规新提问自然更新；摘要仅本人和管理员可见，教师暂不可见。
              <template v-if="!pilotAvailable">校方试点当前已暂停，无法新开启，但你仍可关闭或删除已有记录。</template>
            </p>
          </div>
          <el-switch
            :model-value="recordEnabled"
            :disabled="savingPreference || (!recordEnabled && !canEnableRecord)"
            aria-label="保存提问记录开关"
            @change="handleRecordSwitchChange"
          />
        </div>

        <div :class="['qp-setting-row', { 'qp-setting-row--locked': !recordEnabled }]">
          <div class="qp-setting-copy">
            <strong>学校 AI 分析新文字提问</strong>
            <p>
              开启后，每次只分析一条符合条件的新文字提问（不占答疑次数），不发送历史记录、图片、附件、模板和身份信息；关闭后不再外发，改为只用校内规则判断。
            </p>
            <p class="qp-setting-warn">
              切换提示：开启或关闭此开关都会从更改那一刻重新积累画像，旧摘要和相关反馈不再显示，原答疑对话保留。
              <template v-if="isLegacyNotice">
                当前为旧版仅本人本地授权，开启学校 AI 将按新版试行说明生效（本人和管理员可见摘要）。
              </template>
            </p>
          </div>
          <el-switch
            :model-value="aiEnabled"
            :disabled="savingPreference || !recordEnabled || (!aiEnabled && !canEnableRecord)"
            aria-label="学校 AI 分析新文字提问开关"
            @change="handleAiSwitchChange"
          />
        </div>

        <div class="qp-setting-row qp-setting-row--locked">
          <div class="qp-setting-copy">
            <strong>分享给任课老师</strong>
            <p>当前试行阶段暂不对教师开放（默认关闭，不会向任何老师展示你的提问记录）。</p>
          </div>
          <el-switch :model-value="false" disabled aria-label="分享给任课老师（当前阶段未开放）" />
        </div>

        <div class="qp-setting-row qp-setting-row--locked">
          <div class="qp-setting-copy">
            <strong>用于后续提示</strong>
            <p>当前试点阶段未开放（提问记录不会参与或改变当前答疑回复）。</p>
          </div>
          <el-switch :model-value="false" disabled aria-label="用于后续提示（当前阶段未开放）" />
        </div>

        <div class="qp-danger-zone">
          <p class="qp-footnote">
            删除提问记录不可撤销；删除提问记录不会删除你已有的原答疑对话（原对话需在「对话历史」中单独管理）。
          </p>
          <div class="qp-danger-actions">
            <button
              v-if="recordEnabled"
              type="button"
              class="ghost-button qp-action-btn"
              @click="requestPauseRecording"
            >
              暂停保存
            </button>
            <button
              v-if="deletableSubjects.includes(activeSubject)"
              type="button"
              class="ghost-button ghost-button--danger qp-action-btn"
              @click="openDeleteDialog('subject')"
            >
              删除「{{ activeSubject }}」记录
            </button>
            <button
              type="button"
              class="ghost-button ghost-button--danger qp-action-btn"
              @click="openDeleteDialog('all')"
            >
              删除全部提问记录
            </button>
          </div>
        </div>
      </div>
    </el-dialog>

    <!-- Pause Recording Dialog (supports partial success recovery) -->
    <el-dialog
      v-model="pauseDialogOpen"
      title="暂停保存提问记录"
      width="min(92vw, 480px)"
      class="qp-dialog"
      align-center
      append-to-body
    >
      <div class="qp-dialog-stack">
        <p v-if="pauseStepDone" class="qp-correction-note" role="status">
          ✓ 已暂停保存新的提问记录，后续新答疑不再采集。
        </p>
        <template v-else>
          <p class="qp-copy">
            暂停后，系统会立即停止采集新的提问记录，也不再读取已有记录。原有答疑对话会继续保留在学习记录中。
          </p>
          <p class="qp-footnote">
            你也可以在暂停的同时，一并删除已保存的全部提问记录（不可撤销）。
          </p>
        </template>

        <div v-if="pauseDeleteError" class="qp-error-banner" role="alert">
          <p>{{ pauseDeleteError }}</p>
          <button
            v-if="pauseDeleteNeedsRefresh"
            type="button"
            class="ghost-button qp-action-btn"
            :disabled="pauseProcessing"
            @click="refreshPauseDeleteState"
          >
            刷新最新状态
          </button>
        </div>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="pauseProcessing" @click="pauseDialogOpen = false">
            {{ pauseStepDone ? '稍后处理' : '取消' }}
          </button>
          <button
            v-if="!pauseStepDone"
            type="button"
            class="ghost-button qp-action-btn"
            :disabled="pauseProcessing || pauseDeleteNeedsRefresh"
            @click="confirmPauseRecording(false)"
          >
            {{ pauseProcessing ? '处理中…' : '仅暂停保存' }}
          </button>
          <button
            type="button"
            class="ghost-button ghost-button--danger qp-action-btn"
            :disabled="pauseProcessing || pauseDeleteNeedsRefresh"
            @click="confirmPauseRecording(true)"
          >
            {{ pauseProcessing ? '处理中…' : (pauseStepDone ? '重试删除全部记录' : '暂停并删除全部记录') }}
          </button>
        </div>
      </template>
    </el-dialog>

    <!-- Correction Dialog -->
    <el-dialog
      v-model="correctionDialogOpen"
      title="纠正这条提问记录"
      width="min(92vw, 500px)"
      class="qp-dialog"
      align-center
      append-to-body
      @close="handleCorrectionDialogClose"
    >
      <div class="qp-dialog-stack">
        <p class="qp-copy">
          请选择最符合实际情况的原因。保存后会立即把争议项从近期总结中剔除；当前修订有效期内，你可以随时撤销本次更正。
        </p>

        <fieldset v-if="!correctionMissingTarget" class="qp-radio-group">
          <legend class="sr-only">选择更正原因</legend>
          <label
            v-for="opt in QUESTION_PROFILE_CORRECTION_OPTIONS"
            :key="opt.code"
            :class="['qp-radio-option', { 'qp-radio-option--selected': selectedCorrectionCode === opt.code }]"
          >
            <input
              v-model="selectedCorrectionCode"
              type="radio"
              name="qp-correction-reason"
              :value="opt.code"
            />
            <span>
              <strong>{{ opt.label }}</strong>
              <small>{{ opt.hint }}</small>
            </span>
          </label>
        </fieldset>

        <div v-if="correctionError" class="qp-error-banner" role="alert">
          <p>{{ correctionError }}</p>
          <button
            v-if="correctionNeedsRefresh"
            type="button"
            class="ghost-button qp-action-btn"
            :disabled="loadingSubject || correctionRefreshing"
            @click="refreshCorrectionTarget"
          >
            {{ (loadingSubject || correctionRefreshing) ? '正在刷新…' : '刷新最新版本' }}
          </button>
        </div>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="correctionSubmitting" @click="correctionDialogOpen = false">
            {{ correctionMissingTarget ? '关闭' : '取消' }}
          </button>
          <button
            v-if="!correctionMissingTarget"
            type="button"
            class="qp-primary-btn"
            :disabled="correctionSubmitting || correctionRefreshing || correctionNeedsRefresh || !correctionTarget?.etag"
            @click="submitCorrection"
          >
            {{ correctionSubmitting ? '正在保存…' : '保存更正' }}
          </button>
        </div>
      </template>
    </el-dialog>

    <!-- Delete Confirmation Dialog -->
    <el-dialog
      v-model="deleteDialogOpen"
      :title="deleteDialogTitle"
      width="min(92vw, 480px)"
      class="qp-dialog"
      align-center
      append-to-body
      @close="handleDeleteDialogClose"
    >
      <div class="qp-dialog-stack">
        <p v-if="deleteMode === 'item'" class="qp-copy">
          删除这条提问记录后无法撤销，系统也不会用同一条消息重新生成。你原有的答疑对话仍保留在「对话历史」中。
        </p>
        <p v-else-if="deleteMode === 'subject'" class="qp-copy">
          将删除「{{ activeSubject }}」下已保存的全部提问记录，并重设该学科记录起始时间，删除后不可撤销。你原有的答疑对话仍保留在「对话历史」中。
        </p>
        <template v-else>
          <p class="qp-copy">
            将删除你全部学科的提问记录，并从现在起重新积累，删除后不可撤销。你原有的答疑对话仍保留在「对话历史」中。
          </p>
          <label class="qp-confirm-check">
            <input v-model="deleteAllConfirmed" type="checkbox" />
            <span>我确认删除全部提问记录（不可撤销，不影响原答疑对话）</span>
          </label>
        </template>

        <div v-if="deleteError" class="qp-error-banner" role="alert">
          <p>{{ deleteError }}</p>
          <button
            v-if="deleteNeedsRefresh"
            type="button"
            class="ghost-button qp-action-btn"
            :disabled="loadingSubject || deleteSubmitting || deleteRefreshing"
            @click="refreshDeleteTarget"
          >
            {{ (loadingSubject || deleteRefreshing) ? '正在刷新…' : '刷新最新状态' }}
          </button>
        </div>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="deleteSubmitting" @click="deleteDialogOpen = false">
            {{ deleteMissingTarget ? '关闭' : '取消' }}
          </button>
          <button
            v-if="!deleteMissingTarget"
            type="button"
            class="ghost-button ghost-button--danger qp-action-btn"
            :disabled="deleteSubmitting || deleteRefreshing || deleteNeedsRefresh || (deleteMode === 'item' && !deleteTargetItem?.etag) || (deleteMode === 'all' && !deleteAllConfirmed)"
            @click="confirmDelete"
          >
            {{ deleteSubmitting ? '正在删除…' : '确认删除' }}
          </button>
        </div>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.qp-panel {
  display: grid;
  gap: 16px;
}

.qp-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.qp-status-chip {
  font-size: 12px;
  font-weight: 600;
}

.qp-status-chip[data-active="true"] {
  border-color: rgba(15, 118, 110, 0.35);
  background: rgba(15, 118, 110, 0.1);
  color: var(--brand);
}

.qp-mode-chip[data-ai="true"] {
  border-color: rgba(15, 118, 110, 0.35);
  background: rgba(15, 118, 110, 0.08);
  color: var(--brand);
}

.qp-trial-banner {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid rgba(183, 93, 45, 0.28);
  border-radius: 12px;
  background: rgba(183, 93, 45, 0.06);
  color: var(--ink);
  font-size: 13px;
  line-height: 1.55;
}

.qp-ai-optin {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 44px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-strong);
  cursor: pointer;
}

.qp-ai-optin input {
  margin-top: 4px;
  flex-shrink: 0;
  width: 18px;
  height: 18px;
}

.qp-ai-optin span {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.qp-ai-optin small {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.55;
}

.qp-feedback-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
}

.qp-feedback-label,
.qp-feedback-busy {
  font-size: 13px;
  color: var(--muted);
}

.qp-feedback-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.qp-feedback-btn {
  min-height: 44px;
  min-width: 72px;
  padding: 6px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #ffffff;
  color: var(--ink);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease, color 140ms ease;
}

.qp-feedback-btn:focus-visible,
.qp-feedback-refresh-btn:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.qp-feedback-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.qp-feedback-btn--active {
  border-color: var(--brand);
  background: rgba(15, 118, 110, 0.12);
  color: var(--brand);
  font-weight: 700;
}

.qp-feedback-btn--active-warn {
  border-color: var(--brand-2);
  background: rgba(183, 93, 45, 0.12);
  color: var(--brand-2);
  font-weight: 700;
}

.qp-feedback-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border: 1px solid rgba(185, 28, 28, 0.28);
  border-radius: 10px;
  background: rgba(254, 242, 242, 0.9);
  color: #991b1b;
  font-size: 13px;
  line-height: 1.5;
}

.qp-feedback-refresh-btn {
  min-height: 36px;
  padding: 4px 12px;
  border-radius: 10px;
}

.qp-header-actions,
.qp-compact-actions,
.qp-evidence-toolbar,
.qp-evidence-actions,
.qp-danger-actions,
.qp-dialog-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.qp-primary-btn,
.qp-action-btn,
.qp-subject-tab {
  min-height: 44px;
  padding: 8px 14px;
  border-radius: 12px;
  cursor: pointer;
  line-height: 1.35;
}

.qp-primary-btn {
  border: 1px solid var(--brand);
  background: var(--brand);
  color: #ffffff;
  font-weight: 600;
}

.qp-primary-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.qp-primary-btn:focus-visible,
.qp-action-btn:focus-visible,
.qp-subject-tab:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.qp-compact-body,
.qp-active-body,
.qp-summary-block,
.qp-evidence-section,
.qp-evidence-list,
.qp-observation-list,
.qp-dialog-stack {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.qp-copy {
  margin: 0;
  line-height: 1.65;
  color: var(--ink);
  word-break: break-word;
}

.qp-muted-box,
.qp-notice-box {
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel-strong);
  color: var(--muted);
  display: grid;
  gap: 10px;
  justify-items: start;
}

.qp-subject-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.qp-subject-tab {
  border: 1px solid var(--line);
  background: var(--panel-strong);
  color: var(--ink);
  font-weight: 500;
}

.qp-subject-tab--active {
  border-color: var(--brand);
  background: rgba(15, 118, 110, 0.12);
  color: var(--brand);
  font-weight: 700;
}

.qp-window-meta,
.qp-footnote,
.qp-time {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.55;
}

.qp-observation-card,
.qp-evidence-card {
  display: grid;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel-strong);
  min-width: 0;
}

.qp-observation-text {
  margin: 0;
  line-height: 1.7;
  color: var(--ink);
  word-break: break-word;
}

.qp-chip-hint {
  border-color: rgba(183, 93, 45, 0.35);
  background: rgba(183, 93, 45, 0.08);
  color: var(--brand-2);
}

.qp-evidence-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.qp-evidence-title {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.qp-evidence-title strong {
  word-break: break-word;
}

.qp-abstain-note,
.qp-correction-note,
.qp-error-banner {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.55;
  word-break: break-word;
}

.qp-abstain-note {
  border: 1px solid var(--line);
  background: #ffffff;
  color: var(--muted);
}

.qp-correction-note {
  border: 1px solid rgba(15, 118, 110, 0.3);
  background: rgba(15, 118, 110, 0.08);
  color: var(--ink);
}

.qp-error-banner {
  display: grid;
  gap: 8px;
  justify-items: start;
  border: 1px solid rgba(185, 28, 28, 0.28);
  background: rgba(254, 242, 242, 0.9);
  color: #991b1b;
}

.qp-error-banner p {
  margin: 0;
}

.qp-setting-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-strong);
}

.qp-setting-row--locked {
  opacity: 0.78;
}

.qp-setting-copy {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.qp-setting-copy p {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.55;
}

.qp-setting-copy .qp-setting-warn {
  color: var(--brand-2);
}

.qp-danger-zone {
  display: grid;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}

.qp-radio-group {
  border: 0;
  padding: 0;
  margin: 0;
  display: grid;
  gap: 10px;
}

.qp-radio-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-strong);
  cursor: pointer;
}

.qp-radio-option--selected {
  border-color: var(--brand);
  background: rgba(15, 118, 110, 0.08);
}

.qp-radio-option input {
  margin-top: 4px;
  flex-shrink: 0;
}

.qp-radio-option span {
  display: grid;
  gap: 4px;
}

.qp-radio-option small {
  color: var(--muted);
  line-height: 1.5;
}

.qp-confirm-check {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 44px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-strong);
  cursor: pointer;
  line-height: 1.5;
}

.qp-confirm-check input {
  margin-top: 4px;
  flex-shrink: 0;
}

.qp-dialog-actions {
  justify-content: flex-end;
}

@media (max-width: 640px) {
  .qp-header-actions,
  .qp-compact-actions,
  .qp-evidence-toolbar,
  .qp-evidence-actions,
  .qp-danger-actions,
  .qp-dialog-actions {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    width: 100%;
  }

  .qp-primary-btn,
  .qp-action-btn {
    width: 100%;
    text-align: center;
  }

  .qp-setting-row {
    align-items: center;
  }
}

@media print {
  .qp-header-actions,
  .qp-compact-actions,
  .qp-evidence-toolbar,
  .qp-evidence-actions,
  .qp-subject-bar,
  .qp-feedback-bar,
  .qp-feedback-error {
    display: none !important;
  }
}

:global(.qp-dialog) {
  max-height: 90dvh;
  height: auto;
  align-self: center;
  display: flex;
  flex-direction: column;
  margin: auto !important;
}

:global(.qp-dialog .el-dialog__body) {
  overflow-y: auto;
  min-height: 0;
  padding-block: 12px 16px;
}

:global(.qp-dialog .el-dialog__footer) {
  border-top: 1px solid var(--line);
  padding-top: 12px;
}
</style>
