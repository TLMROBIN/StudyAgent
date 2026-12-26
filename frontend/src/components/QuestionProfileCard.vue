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
  updateQuestionProfilePreferences,
} from '../utils/api'
import { AUTH_BOUNDARY_KEY, GENERATION_KEY, SESSION_EXPIRED_EVENT } from '../utils/authSession'
import {
  canStudentEnableRecording,
  clearGrowthReturnState,
  consumeGrowthReturnState,
  formatAbstainReason,
  formatActionLabel,
  formatCampusTime,
  formatCorrectionBadge,
  formatSourceStatus,
  formatSupportDependency,
  formatUptakeStatus,
  isGlobalProfileEnabled,
  QUESTION_PROFILE_CORRECTION_OPTIONS,
  resolvePilotSubjects,
  resolveRevisionTag,
  saveGrowthReturnState,
  type EvidenceCorrectionCode,
  type QuestionProfileEvidenceItem,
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

const preferences = ref<QuestionProfilePreferences | null>(null)
const activeSubject = ref<string>('物理')
const summary = ref<QuestionProfileSummary | null>(null)
const evidenceItems = ref<QuestionProfileEvidenceItem[]>([])
const nextCursor = ref<string | null>(null)
const hasMoreEvidence = ref(false)
const evidenceExpanded = ref(false)
const showAllObservations = ref(false)
const statusAnnouncement = ref('')

// Settings dialog state
const settingsDialogOpen = ref(false)
const settingsConflictError = ref('')

// Pause / opt-out confirm dialog
const pauseDialogOpen = ref(false)
const pauseProcessing = ref(false)

// Correction dialog state (preserved on 4xx/409 so student can refresh and retry)
const correctionDialogOpen = ref(false)
const correctionTarget = ref<QuestionProfileEvidenceItem | null>(null)
const selectedCorrectionCode = ref<EvidenceCorrectionCode>('from_teacher_or_template')
const correctionSubmitting = ref(false)
const correctionError = ref('')
const correctionNeedsRefresh = ref(false)
const undoingEvidenceIds = ref<Set<number>>(new Set())

// Delete dialog state
type DeleteMode = 'item' | 'subject' | 'all'
const deleteDialogOpen = ref(false)
const deleteMode = ref<DeleteMode>('item')
const deleteTargetItem = ref<QuestionProfileEvidenceItem | null>(null)
const deleteAllConfirmed = ref(false)
const deleteSubmitting = ref(false)
const deleteError = ref('')

let activeController: AbortController | null = null
let requestEpoch = 0

const isStudent = computed(() => auth.user?.role === 'student')
const pilotSubjects = computed(() => resolvePilotSubjects(preferences.value))
const globalEnabled = computed(() => isGlobalProfileEnabled(preferences.value))
const canEnableRecord = computed(() => canStudentEnableRecording(preferences.value))
const recordEnabled = computed(() => Boolean(preferences.value?.record_enabled))
const currentPrefTag = computed(() => resolveRevisionTag(preferences.value?.etag, preferences.value?.revision))

const visibleObservations = computed(() => {
  const list = summary.value?.observations || []
  return showAllObservations.value ? list : list.slice(0, 2)
})

const hasHiddenObservations = computed(() => (summary.value?.observations?.length || 0) > 2)

const statusBadgeText = computed(() => {
  if (!preferences.value) return '○ 未开启'
  if (!globalEnabled.value) return '○ 试点已暂停'
  if (!recordEnabled.value) return '○ 默认关闭'
  return '● 记录已开启'
})

const summaryHeadlineCopy = computed(() => {
  if (!preferences.value) return ''
  if (!globalEnabled.value) {
    return '校方当前已暂停提问记录试点，不影响正常答疑。你仍可随时确认关闭或删除已有记录。'
  }
  if (!recordEnabled.value) {
    return '默认关闭，不影响当前答疑。开启后仅记录开启后完成的物理、语文合规普通答疑，仅你自己可见。'
  }
  const st = summary.value?.status
  if (st === 'no_evidence') {
    return '这个学科暂时还没有可核对的提问记录。只有在开启记录后完成的合规普通答疑才会生成记录。'
  }
  if (st === 'collecting') {
    return '这个学科暂时只有少量可核对的记录。积累到足够多道可独立识别的题后，才会展示有限的近期观察。'
  }
  if (st === 'disabled') {
    return '当前未开启提问记录。原有答疑体验保持不变。'
  }
  return ''
})

function abortInFlight() {
  activeController?.abort()
  activeController = null
}

function resetAllState() {
  requestEpoch += 1
  abortInFlight()
  available.value = false
  loadingPrefs.value = false
  loadingSubject.value = false
  loadingMoreEvidence.value = false
  savingPreference.value = false
  loadError.value = ''
  subjectError.value = ''
  preferences.value = null
  summary.value = null
  evidenceItems.value = []
  nextCursor.value = null
  hasMoreEvidence.value = false
  evidenceExpanded.value = false
  showAllObservations.value = false
  settingsDialogOpen.value = false
  settingsConflictError.value = ''
  pauseDialogOpen.value = false
  pauseProcessing.value = false
  correctionDialogOpen.value = false
  correctionTarget.value = null
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  undoingEvidenceIds.value = new Set()
  deleteDialogOpen.value = false
  deleteTargetItem.value = null
  deleteAllConfirmed.value = false
  deleteError.value = ''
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

async function loadProfile(options: { preserveReturn?: boolean } = {}) {
  if (!isStudent.value || !auth.accessToken) {
    resetAllState()
    return
  }
  const epoch = ++requestEpoch
  abortInFlight()
  const controller = new AbortController()
  activeController = controller
  loadingPrefs.value = true
  loadError.value = ''

  try {
    const prefs = await fetchQuestionProfilePreferences(controller.signal)
    if (epoch !== requestEpoch || !isStudent.value) return
    preferences.value = prefs
    available.value = true

    const subjects = resolvePilotSubjects(prefs)
    const querySubject = typeof route.query.subject === 'string' ? route.query.subject.trim() : ''
    const returnState = options.preserveReturn ? consumeGrowthReturnState(auth.user?.id) : null
    const preferredSubject = returnState?.subject || querySubject || activeSubject.value
    activeSubject.value = subjects.includes(preferredSubject) ? preferredSubject : subjects[0]

    if (prefs.record_enabled || returnState) {
      await loadSubjectData(activeSubject.value, { epoch, signal: controller.signal })
      if (epoch !== requestEpoch) return
      if (returnState) {
        evidenceExpanded.value = true
        await nextTick()
        window.scrollTo({ top: returnState.scrollY, behavior: 'auto' })
        if (returnState.expandedEvidenceId) {
          const targetBtn = document.getElementById(`qp-locate-${returnState.expandedEvidenceId}`)
          targetBtn?.focus()
        }
      }
    } else {
      summary.value = null
      evidenceItems.value = []
      nextCursor.value = null
      hasMoreEvidence.value = false
    }
  } catch (error) {
    if (epoch !== requestEpoch || controller.signal.aborted) return
    const status = extractHttpStatus(error)
    // 404/403 means feature disabled or student not in pilot: keep original growth page quiet.
    if (status === 404 || status === 403) {
      available.value = false
      preferences.value = null
      return
    }
    available.value = true
    loadError.value = '提问记录状态暂时无法加载，不影响查看其他成长数据。'
  } finally {
    if (epoch === requestEpoch) {
      loadingPrefs.value = false
    }
  }
}

async function loadSubjectData(
  subject: string,
  opts: { epoch?: number; signal?: AbortSignal } = {},
) {
  const epoch = opts.epoch ?? requestEpoch
  loadingSubject.value = true
  subjectError.value = ''
  showAllObservations.value = false

  try {
    const [summaryData, evidenceData] = await Promise.all([
      fetchQuestionProfileSummary(subject, opts.signal),
      fetchQuestionProfileEvidence(subject, { limit: 10, signal: opts.signal }),
    ])
    if (epoch !== requestEpoch) return
    summary.value = summaryData
    evidenceItems.value = evidenceData.items || []
    nextCursor.value = evidenceData.next_cursor ?? null
    hasMoreEvidence.value = Boolean(evidenceData.has_more && evidenceData.next_cursor)
  } catch (error) {
    if (epoch !== requestEpoch || opts.signal?.aborted) return
    subjectError.value = '当前学科的提问记录加载失败，请稍后重试。'
  } finally {
    if (epoch === requestEpoch) {
      loadingSubject.value = false
    }
  }
}

async function selectSubject(subject: string) {
  if (subject === activeSubject.value || loadingSubject.value) return
  activeSubject.value = subject
  if (preferences.value?.record_enabled) {
    await loadSubjectData(subject)
  }
}

async function loadMoreEvidence() {
  if (!nextCursor.value || loadingMoreEvidence.value) return
  const epoch = requestEpoch
  loadingMoreEvidence.value = true
  try {
    const page = await fetchQuestionProfileEvidence(activeSubject.value, {
      cursor: nextCursor.value,
      limit: 10,
    })
    if (epoch !== requestEpoch) return
    const existingIds = new Set(evidenceItems.value.map((item) => item.id))
    const appended = (page.items || []).filter((item) => !existingIds.has(item.id))
    evidenceItems.value = [...evidenceItems.value, ...appended]
    nextCursor.value = page.next_cursor ?? null
    hasMoreEvidence.value = Boolean(page.has_more && page.next_cursor)
  } catch (error) {
    if (epoch !== requestEpoch) return
    ElMessage.error(extractApiMessage(error, '加载更多记录失败，请稍后重试'))
  } finally {
    if (epoch === requestEpoch) {
      loadingMoreEvidence.value = false
    }
  }
}

async function enableRecording() {
  if (!preferences.value || !canEnableRecord.value || savingPreference.value) return
  savingPreference.value = true
  settingsConflictError.value = ''
  try {
    const updated = await updateQuestionProfilePreferences(
      {
        record_enabled: true,
        teacher_share_enabled: false,
        history_enabled: false,
        notice_version: preferences.value.notice_version || 'p1-v1',
      },
      currentPrefTag.value,
    )
    preferences.value = updated
    statusAnnouncement.value = '已开启我的提问记录，仅记录开启后完成的物理和语文合规答疑。'
    ElMessage.success('已开启我的提问记录')
    await loadSubjectData(activeSubject.value)
  } catch (error) {
    const status = extractHttpStatus(error)
    if (status === 409) {
      settingsConflictError.value = '你的设置在别处已更新，请先刷新最新状态后再操作。'
      ElMessage.warning('设置版本已更新，请刷新后再试')
    } else {
      ElMessage.error(extractApiMessage(error, '暂时无法开启提问记录，请稍后重试'))
    }
  } finally {
    savingPreference.value = false
  }
}

function requestPauseRecording() {
  if (!preferences.value) return
  pauseDialogOpen.value = true
}

async function confirmPauseRecording(alsoDeleteAll: boolean) {
  if (!preferences.value || pauseProcessing.value) return
  pauseProcessing.value = true
  settingsConflictError.value = ''
  try {
    const updated = await updateQuestionProfilePreferences(
      {
        record_enabled: false,
        teacher_share_enabled: false,
        history_enabled: false,
      },
      currentPrefTag.value,
    )
    preferences.value = updated

    if (alsoDeleteAll) {
      const nextTag = resolveRevisionTag(updated.etag, updated.revision)
      await deleteAllQuestionProfileEvidence(nextTag, updated.generation)
      const refreshed = await fetchQuestionProfilePreferences()
      preferences.value = refreshed
      ElMessage.success('已暂停保存并删除全部提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已暂停保存并删除全部提问记录。'
    } else {
      ElMessage.success('已暂停保存提问记录')
      statusAnnouncement.value = '已暂停保存提问记录，后续新答疑不再记录。'
    }

    summary.value = null
    evidenceItems.value = []
    nextCursor.value = null
    hasMoreEvidence.value = false
    evidenceExpanded.value = false
    pauseDialogOpen.value = false
    settingsDialogOpen.value = false
  } catch (error) {
    const status = extractHttpStatus(error)
    if (status === 409) {
      settingsConflictError.value = '设置版本已变化，请先刷新后再提交。'
      ElMessage.warning('设置版本已变化，请刷新后再试')
    } else {
      ElMessage.error(extractApiMessage(error, '操作未能完成，请稍后重试'))
    }
  } finally {
    pauseProcessing.value = false
  }
}

function handleRecordSwitchChange(nextValue: boolean | string | number) {
  if (nextValue === true) {
    void enableRecording()
  } else {
    requestPauseRecording()
  }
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
  correctionTarget.value = item
  const currentCode = item.correction_code
  const validExisting = QUESTION_PROFILE_CORRECTION_OPTIONS.find((opt) => opt.code === currentCode)
  selectedCorrectionCode.value = validExisting ? validExisting.code : 'from_teacher_or_template'
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  correctionDialogOpen.value = true
}

async function refreshCorrectionTarget() {
  const target = correctionTarget.value
  if (!target) return
  await loadSubjectData(activeSubject.value)
  const latest = evidenceItems.value.find((item) => item.id === target.id)
  if (!latest) {
    correctionError.value = '这条记录已被删除或不再有效。'
    correctionNeedsRefresh.value = false
    return
  }
  correctionTarget.value = latest
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  ElMessage.info('已同步最新版本，可继续提交你的更正')
}

async function submitCorrection() {
  const target = correctionTarget.value
  if (!target || correctionSubmitting.value) return
  correctionSubmitting.value = true
  correctionError.value = ''
  correctionNeedsRefresh.value = false
  const tag = resolveRevisionTag(target.etag, target.revision)
  try {
    const updated = await patchQuestionProfileEvidence(
      target.id,
      { action: 'correct', reason_code: selectedCorrectionCode.value },
      tag,
    )
    evidenceItems.value = evidenceItems.value.map((item) => (item.id === updated.id ? updated : item))
    correctionDialogOpen.value = false
    correctionTarget.value = null
    ElMessage.success('已保存你的更正，近期总结已按有效记录重算')
    statusAnnouncement.value = '已保存更正并更新近期总结。'
    await loadSubjectData(activeSubject.value)
  } catch (error) {
    const status = extractHttpStatus(error)
    if (status === 409) {
      correctionError.value = '这条记录的版本已变化。你的选择仍保留在这里，请先刷新最新版本再提交。'
      correctionNeedsRefresh.value = true
    } else if (status === 400 || status === 422) {
      correctionError.value = `${extractApiMessage(error, '当前更正暂未生效')}。你的选择已保留，请刷新后核对。`
      correctionNeedsRefresh.value = true
    } else {
      correctionError.value = extractApiMessage(error, '提交更正失败，你的选择已保留，请稍后重试。')
    }
  } finally {
    correctionSubmitting.value = false
  }
}

async function undoCorrection(item: QuestionProfileEvidenceItem) {
  if (undoingEvidenceIds.value.has(item.id)) return
  const nextSet = new Set(undoingEvidenceIds.value)
  nextSet.add(item.id)
  undoingEvidenceIds.value = nextSet
  try {
    const tag = resolveRevisionTag(item.etag, item.revision)
    const updated = await patchQuestionProfileEvidence(
      item.id,
      { action: 'undo_correction' },
      tag,
    )
    evidenceItems.value = evidenceItems.value.map((row) => (row.id === updated.id ? updated : row))
    ElMessage.success('已撤销刚才的更正')
    statusAnnouncement.value = '已撤销更正并恢复有效记录。'
    await loadSubjectData(activeSubject.value)
  } catch (error) {
    const status = extractHttpStatus(error)
    if (status === 409) {
      ElMessage.warning('记录版本已更新，请刷新后再试撤销')
    } else {
      ElMessage.error(extractApiMessage(error, '撤销更正失败，请稍后重试'))
    }
  } finally {
    const afterSet = new Set(undoingEvidenceIds.value)
    afterSet.delete(item.id)
    undoingEvidenceIds.value = afterSet
  }
}

function openDeleteDialog(mode: DeleteMode, item: QuestionProfileEvidenceItem | null = null) {
  deleteMode.value = mode
  deleteTargetItem.value = item
  deleteAllConfirmed.value = false
  deleteError.value = ''
  deleteDialogOpen.value = true
}

const deleteDialogTitle = computed(() => {
  if (deleteMode.value === 'item') return '删除这条提问记录'
  if (deleteMode.value === 'subject') return `删除「${activeSubject.value}」全部提问记录`
  return '删除我的全部提问记录'
})

async function confirmDelete() {
  if (deleteSubmitting.value) return
  if (deleteMode.value === 'all' && !deleteAllConfirmed.value) return
  deleteSubmitting.value = true
  deleteError.value = ''

  try {
    if (deleteMode.value === 'item' && deleteTargetItem.value) {
      const target = deleteTargetItem.value
      const tag = resolveRevisionTag(target.etag, target.revision)
      await deleteQuestionProfileEvidenceItem(target.id, tag)
      evidenceItems.value = evidenceItems.value.filter((row) => row.id !== target.id)
      ElMessage.success('已删除该条提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已删除该条提问记录。'
      deleteDialogOpen.value = false
      if (preferences.value?.record_enabled) {
        await loadSubjectData(activeSubject.value)
      }
    } else if (deleteMode.value === 'subject') {
      await deleteQuestionProfileSubjectEvidence(activeSubject.value, currentPrefTag.value)
      ElMessage.success(`已删除「${activeSubject.value}」提问记录（原答疑对话已保留）`)
      statusAnnouncement.value = `已删除${activeSubject.value}提问记录。`
      deleteDialogOpen.value = false
      await loadProfile()
    } else if (deleteMode.value === 'all' && preferences.value) {
      await deleteAllQuestionProfileEvidence(currentPrefTag.value, preferences.value.generation)
      ElMessage.success('已删除全部提问记录（原答疑对话已保留）')
      statusAnnouncement.value = '已删除全部提问记录。'
      deleteDialogOpen.value = false
      settingsDialogOpen.value = false
      await loadProfile()
    }
  } catch (error) {
    const status = extractHttpStatus(error)
    if (status === 409) {
      deleteError.value = '记录版本已变化，请先刷新最新状态后再删除。'
    } else {
      deleteError.value = extractApiMessage(error, '删除未能完成，请稍后重试。')
    }
  } finally {
    deleteSubmitting.value = false
  }
}

function handleAuthBoundaryStorage(event: StorageEvent) {
  if (event.key === GENERATION_KEY || event.key === AUTH_BOUNDARY_KEY) {
    clearGrowthReturnState()
    resetAllState()
  }
}

function handleSessionExpired() {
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
  window.addEventListener(SESSION_EXPIRED_EVENT, handleSessionExpired)
  if (isStudent.value && auth.accessToken) {
    void loadProfile({ preserveReturn: true })
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('storage', handleAuthBoundaryStorage)
  window.removeEventListener(SESSION_EXPIRED_EVENT, handleSessionExpired)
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
          <span class="detail-chip qp-status-chip" :data-active="recordEnabled && globalEnabled">
            {{ statusBadgeText }}
          </span>
        </div>
      </div>
      <div class="qp-header-actions">
        <button
          v-if="!recordEnabled && canEnableRecord && !loadError"
          type="button"
          class="qp-primary-btn"
          :disabled="savingPreference || loadingPrefs"
          @click="enableRecording"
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
      <div v-if="!recordEnabled || !globalEnabled" class="qp-compact-body">
        <p class="panel-subcopy qp-copy">{{ summaryHeadlineCopy }}</p>
        <div v-if="!globalEnabled" class="qp-compact-actions">
          <button
            v-if="recordEnabled"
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
        <div class="qp-subject-bar" role="tablist" aria-label="试点学科切换">
          <button
            v-for="subj in pilotSubjects"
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
          <button type="button" class="ghost-button qp-action-btn" @click="loadSubjectData(activeSubject)">重新加载</button>
        </div>

        <template v-else>
          <!-- Summary area -->
          <div class="qp-summary-block">
            <p v-if="summaryHeadlineCopy" class="qp-copy">{{ summaryHeadlineCopy }}</p>

            <template v-if="summary?.status === 'ready' && visibleObservations.length">
              <p class="qp-window-meta">
                近 {{ summary.window_days }} 天 · {{ activeSubject }} · 可对照独立题 {{ summary.known_tasks }} / {{ summary.distinct_tasks }} 道（仅作个人自查，不作评价或评分）
              </p>
              <div class="qp-observation-list">
                <article
                  v-for="(obs, idx) in visibleObservations"
                  :key="obs.id || idx"
                  class="qp-observation-card"
                >
                  <p class="qp-observation-text">{{ obs.text }}</p>
                  <div class="detail-chip-group qp-meta-chips">
                    <span v-if="typeof obs.supporting_tasks === 'number'" class="detail-chip">
                      支持题数：{{ obs.supporting_tasks }} 道
                    </span>
                    <span v-if="typeof obs.source_count === 'number'" class="detail-chip">
                      来源记录：{{ obs.source_count }} 条
                    </span>
                    <span v-if="obs.after_hint === true" class="detail-chip qp-chip-hint">
                      提示后补充（非独立理解）
                    </span>
                    <span v-else-if="obs.after_hint === false" class="detail-chip">
                      提示前已表述
                    </span>
                    <span v-if="obs.context_label" class="detail-chip detail-chip--muted">
                      适用情境：{{ obs.context_label }}
                    </span>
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
              说明：近期记录较多，当前仅按最近窗口内有限样本整理。
            </p>
            <p v-if="summary?.partial_generation_notice" class="qp-footnote">
              说明：部分记录未能生成，不影响你的正常答疑。
            </p>
            <p v-if="summary?.abstain_notice" class="qp-footnote">
              {{ summary.abstain_notice }}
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
                    <strong>{{ item.task_label || '当前题目记录' }}</strong>
                    <span class="qp-time">{{ formatCampusTime(item.occurred_at) }}</span>
                  </div>
                  <span class="detail-chip qp-state-chip">
                    <template v-if="item.correction_code">✓ 已更正</template>
                    <template v-else-if="item.state === 'abstained'">△ 证据不足已留空</template>
                    <template v-else>● 可核对</template>
                  </span>
                </header>

                <div v-if="item.actions?.length" class="detail-chip-group qp-meta-chips">
                  <span v-for="act in item.actions" :key="act" class="detail-chip">
                    {{ formatActionLabel(act) }}
                  </span>
                </div>

                <dl class="qp-fact-list">
                  <div v-if="item.question_summary" class="qp-fact-row">
                    <dt>你问的是</dt>
                    <dd>{{ item.question_summary }}</dd>
                  </div>
                  <div class="qp-fact-row">
                    <dt>当时你已经说到</dt>
                    <dd>{{ item.basis_summary || '未看到可核对的明确依据（已留空）' }}</dd>
                  </div>
                  <div v-if="item.after_hint_summary" class="qp-fact-row">
                    <dt>得到提示后，你补充了</dt>
                    <dd>
                      {{ item.after_hint_summary }}
                      <span class="qp-inline-note">（提示后补充，不直接计为独立理解）</span>
                    </dd>
                  </div>
                </dl>

                <div class="detail-chip-group qp-meta-chips">
                  <span class="detail-chip detail-chip--muted">来源：{{ formatSourceStatus(item.source_status) }}</span>
                  <span v-if="formatSupportDependency(item.support_dependency)" class="detail-chip detail-chip--muted">
                    {{ formatSupportDependency(item.support_dependency) }}
                  </span>
                  <span class="detail-chip detail-chip--muted">后续利用：{{ formatUptakeStatus(item.uptake_status) }}</span>
                </div>

                <p v-if="item.state === 'abstained' || item.abstain_reason" class="qp-abstain-note">
                  {{ formatAbstainReason(item.abstain_reason) }}
                </p>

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
                    v-if="item.correction_code && item.can_undo_correction !== false"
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
        <p v-if="settingsConflictError" class="qp-error-banner" role="alert">
          {{ settingsConflictError }}
          <button type="button" class="ghost-button qp-action-btn" @click="loadProfile()">刷新最新设置</button>
        </p>

        <div class="qp-setting-row">
          <div class="qp-setting-copy">
            <strong>保存提问记录</strong>
            <p>
              仅记录开启后完成的物理、语文合规普通答疑，仅你自己可见。
              <template v-if="!globalEnabled">校方试点当前已暂停，无法新开启，但你仍可关闭或删除已有记录。</template>
            </p>
          </div>
          <el-switch
            :model-value="recordEnabled"
            :disabled="savingPreference || (!recordEnabled && !canEnableRecord)"
            aria-label="保存提问记录开关"
            @change="handleRecordSwitchChange"
          />
        </div>

        <div class="qp-setting-row qp-setting-row--locked">
          <div class="qp-setting-copy">
            <strong>分享给任课老师</strong>
            <p>当前试点阶段未开放（默认关闭，不会向任何老师展示你的提问记录）。</p>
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

    <!-- Pause Recording Dialog -->
    <el-dialog
      v-model="pauseDialogOpen"
      title="暂停保存提问记录"
      width="min(92vw, 480px)"
      class="qp-dialog"
      align-center
      append-to-body
    >
      <div class="qp-dialog-stack">
        <p class="qp-copy">
          暂停后，系统会立即停止采集新的提问记录，也不再读取已有记录。原有答疑对话会继续保留在学习记录中。
        </p>
        <p class="qp-footnote">
          你也可以在暂停的同时，一并删除已保存的全部提问记录（不可撤销）。
        </p>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="pauseProcessing" @click="pauseDialogOpen = false">
            取消
          </button>
          <button type="button" class="ghost-button qp-action-btn" :disabled="pauseProcessing" @click="confirmPauseRecording(false)">
            {{ pauseProcessing ? '处理中…' : '仅暂停保存' }}
          </button>
          <button type="button" class="ghost-button ghost-button--danger qp-action-btn" :disabled="pauseProcessing" @click="confirmPauseRecording(true)">
            {{ pauseProcessing ? '处理中…' : '暂停并删除全部记录' }}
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
    >
      <div v-if="correctionTarget" class="qp-dialog-stack">
        <p class="qp-copy">
          请选择最符合实际情况的原因。保存后会立即把争议项从近期总结中剔除；当前修订有效期内，你可以随时撤销本次更正。
        </p>

        <fieldset class="qp-radio-group">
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
            @click="refreshCorrectionTarget"
          >
            刷新最新版本
          </button>
        </div>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="correctionSubmitting" @click="correctionDialogOpen = false">
            取消
          </button>
          <button type="button" class="qp-primary-btn" :disabled="correctionSubmitting" @click="submitCorrection">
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
            将删除你全部学科的提问记录并重置记录世代，删除后不可撤销。你原有的答疑对话仍保留在「对话历史」中。
          </p>
          <label class="qp-confirm-check">
            <input v-model="deleteAllConfirmed" type="checkbox" />
            <span>我确认删除全部提问记录（不可撤销，不影响原答疑对话）</span>
          </label>
        </template>

        <div v-if="deleteError" class="qp-error-banner" role="alert">
          <p>{{ deleteError }}</p>
          <button type="button" class="ghost-button qp-action-btn" @click="loadProfile()">刷新最新状态</button>
        </div>
      </div>
      <template #footer>
        <div class="qp-dialog-actions">
          <button type="button" class="ghost-button qp-action-btn" :disabled="deleteSubmitting" @click="deleteDialogOpen = false">
            取消
          </button>
          <button
            type="button"
            class="ghost-button ghost-button--danger qp-action-btn"
            :disabled="deleteSubmitting || (deleteMode === 'all' && !deleteAllConfirmed)"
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
.qp-time,
.qp-inline-note {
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

.qp-fact-list {
  margin: 0;
  display: grid;
  gap: 8px;
}

.qp-fact-row {
  display: grid;
  gap: 2px;
}

.qp-fact-row dt {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
}

.qp-fact-row dd {
  margin: 0;
  line-height: 1.6;
  color: var(--ink);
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
  .qp-subject-bar {
    display: none !important;
  }
}

:global(.qp-dialog) {
  max-height: 90dvh;
  display: flex;
  flex-direction: column;
  margin: 0 auto !important;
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
