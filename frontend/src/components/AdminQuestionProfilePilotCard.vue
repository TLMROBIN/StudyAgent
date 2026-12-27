<script setup lang="ts">
import axios from 'axios'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { useAuthStore } from '../stores/auth'
import {
  fetchQuestionProfileAdminStatus,
  updateQuestionProfileAdminConfig,
  type QuestionProfileAdminStatus,
  type QuestionProfilePilotSubject,
} from '../utils/api'
import {
  AUTH_BOUNDARY_EVENT,
  AUTH_BOUNDARY_KEY,
  generation,
  GENERATION_KEY,
  SESSION_EXPIRED_EVENT,
} from '../utils/authSession'
import {
  DEFAULT_PILOT_SUBJECTS,
  QUESTION_PROFILE_TRIAL_DISCLAIMER,
} from '../utils/questionProfile'

const PILOT_SUBJECT_OPTIONS: readonly QuestionProfilePilotSubject[] = [...DEFAULT_PILOT_SUBJECTS]
const WORKER_HIDDEN_TEXT = '未开启或已隐藏（试点人数少于 10 人时隐藏明细）'

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.role === 'admin')

const status = ref<QuestionProfileAdminStatus | null>(null)
const draftSubjects = ref<QuestionProfilePilotSubject[]>([])
const draftAllStudents = ref(false)
const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const actionError = ref('')
const conflictDetected = ref(false)

let activeController: AbortController | null = null
let requestEpoch = 0

function abortActiveRequest() {
  activeController?.abort()
  activeController = null
}

function clearState() {
  requestEpoch += 1
  abortActiveRequest()
  status.value = null
  draftSubjects.value = []
  draftAllStudents.value = false
  loading.value = false
  saving.value = false
  loadError.value = ''
  actionError.value = ''
  conflictDetected.value = false
}

function syncDraftFromStatus(data: QuestionProfileAdminStatus) {
  draftSubjects.value = [...data.subjects]
  draftAllStudents.value = data.all_students
}

function sortSubjects(list: readonly QuestionProfilePilotSubject[]): QuestionProfilePilotSubject[] {
  return PILOT_SUBJECT_OPTIONS.filter((subject) => list.includes(subject))
}

const normalizedDraftSubjects = computed(() => sortSubjects(draftSubjects.value))
const preservedClassroomCount = computed(() => status.value?.classroom_ids.length ?? 0)
const preservedStudentCount = computed(() => status.value?.student_ids.length ?? 0)
const hasPreservedScope = computed(() => preservedClassroomCount.value > 0 || preservedStudentCount.value > 0)

const scopeSummaryLabel = computed(() => {
  if (!status.value) return '未配置'
  if (status.value.all_students) return '全校学生'
  if (status.value.classroom_ids.length > 0 || status.value.student_ids.length > 0) {
    return '按班级或指定学生'
  }
  return '未配置'
})

const selectedSubjectsLabel = computed(() => {
  if (!status.value || !status.value.subjects.length) return '未选择'
  return sortSubjects(status.value.subjects).join('、')
})

const updatedAtLabel = computed(() => formatBeijingTime(status.value?.updated_at))

const workerSummaryLabel = computed(() => {
  const worker = status.value?.worker
  if (!worker) return WORKER_HIDDEN_TEXT
  const parts = [`队列 ${worker.queue_depth} / ${worker.queue_capacity}`]
  if (typeof worker.counters.ready === 'number') {
    parts.push(`已就绪 ${worker.counters.ready}`)
  }
  if (typeof worker.completion_to_record_p95_seconds === 'number') {
    parts.push(`P95 ${worker.completion_to_record_p95_seconds.toFixed(1)}s`)
  }
  return parts.join(' · ')
})

const hasScopeChanges = computed(() => {
  if (!status.value) return false
  if (draftAllStudents.value !== status.value.all_students) return true
  const current = sortSubjects(status.value.subjects)
  const next = normalizedDraftSubjects.value
  return current.length !== next.length || current.some((item, idx) => item !== next[idx])
})

const validationHint = computed(() => {
  if (!status.value) return ''
  if (!normalizedDraftSubjects.value.length) {
    return status.value.enabled
      ? '请至少勾选一个学科（物理或语文），如需停止采集请点击「暂停试行」。'
      : '请至少勾选一个学科（物理或语文）才能开启试行。'
  }
  if (!draftAllStudents.value && !hasPreservedScope.value) {
    return status.value.enabled
      ? '运行中须勾选「全校学生」或保留已有指定范围，如需停止采集请点击「暂停试行」。'
      : '须开启「全校学生」或先指定试点范围（班级/学生），才能开启试行。'
  }
  return ''
})

const canStartPilot = computed(() => (
  Boolean(status.value && !status.value.enabled)
  && normalizedDraftSubjects.value.length > 0
  && (draftAllStudents.value || hasPreservedScope.value)
))

const canSaveRunningScope = computed(() => (
  Boolean(status.value && status.value.enabled)
  && hasScopeChanges.value
  && normalizedDraftSubjects.value.length > 0
  && (draftAllStudents.value || hasPreservedScope.value)
))

function formatBeijingTime(value?: string | null): string {
  if (!value) return '尚未配置'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

function classifyError(error: unknown, phase: 'load' | 'save'): { message: string; isConflict: boolean } {
  if (axios.isAxiosError(error)) {
    const httpStatus = error.response?.status
    const rawDetail = error.response?.data?.detail
    const detail = typeof rawDetail === 'string' ? rawDetail.trim() : ''
    if (httpStatus === 409) {
      if (detail.includes('当前部署未开放提问记录试点')) {
        return { message: `${detail}，请确认部署配置后刷新。`, isConflict: true }
      }
      return { message: '配置已被其他人更新，请刷新后确认最新状态再操作', isConflict: true }
    }
    if (httpStatus === 401) {
      return { message: '登录状态已失效，请重新登录后再操作。', isConflict: false }
    }
    if (httpStatus === 403) {
      return { message: '当前账号没有管理员权限，无法管理提问画像试行配置。', isConflict: false }
    }
    if (httpStatus === 422) {
      return {
        message: detail || '配置参数无效，请确认已勾选学科与有效开放范围后重试。',
        isConflict: false,
      }
    }
    if (httpStatus === 503) {
      return { message: '提问画像服务暂时不可用，请稍后重试。', isConflict: false }
    }
  }
  if (error instanceof Error && error.message.trim() && phase === 'save') {
    return { message: error.message.trim(), isConflict: false }
  }
  return {
    message: phase === 'load'
      ? '提问画像试行状态加载失败，请刷新重试。'
      : '配置提交失败，请检查网络或刷新状态后重试。',
    isConflict: false,
  }
}

function isSameAuthContext(opGen: string, opAdminId: number | undefined): boolean {
  return generation() === opGen
    && auth.user?.id === opAdminId
    && auth.user?.role === 'admin'
    && Boolean(auth.accessToken)
}

async function loadStatus(options: { preserveOnFailure?: boolean } = {}) {
  if (!isAdmin.value || !auth.accessToken) {
    clearState()
    return
  }
  const opEpoch = ++requestEpoch
  const opGen = generation()
  const opAdminId = auth.user?.id

  abortActiveRequest()
  const controller = new AbortController()
  activeController = controller
  loading.value = true
  if (!options.preserveOnFailure) {
    loadError.value = ''
    actionError.value = ''
    conflictDetected.value = false
  }

  try {
    const data = await fetchQuestionProfileAdminStatus(controller.signal)
    if (opEpoch !== requestEpoch || !isSameAuthContext(opGen, opAdminId)) {
      return
    }
    status.value = data
    syncDraftFromStatus(data)
    loadError.value = ''
    actionError.value = ''
    conflictDetected.value = false
  } catch (error) {
    if (controller.signal.aborted || opEpoch !== requestEpoch || !isSameAuthContext(opGen, opAdminId)) {
      return
    }
    const { message } = classifyError(error, 'load')
    if (options.preserveOnFailure && status.value) {
      actionError.value = `配置已保存，但回读最新状态失败：${message}`
    } else {
      status.value = null
      loadError.value = message
    }
  } finally {
    if (opEpoch === requestEpoch) {
      loading.value = false
    }
    if (activeController === controller) {
      activeController = null
    }
  }
}

function describeTargetScope(allStudents: boolean, classroomCount: number, studentCount: number): string {
  if (allStudents) {
    return classroomCount > 0 || studentCount > 0
      ? `全校学生（同时保留已有指定范围：${classroomCount} 班 / ${studentCount} 人）`
      : '全校学生'
  }
  if (classroomCount > 0 || studentCount > 0) {
    return `仅已有指定范围（${classroomCount} 班 / ${studentCount} 人）`
  }
  return '未配置'
}

async function submitConfig(mode: 'start_pilot' | 'adjust_scope' | 'pause_pilot') {
  const current = status.value
  if (!current || saving.value || loading.value || conflictDetected.value) {
    return
  }
  if (!current.etag || !current.etag.trim()) {
    actionError.value = '缺少当前配置修订版本，请先点击刷新。'
    return
  }

  const subjectsForWrite = mode === 'pause_pilot'
    ? sortSubjects(current.subjects)
    : normalizedDraftSubjects.value
  const allStudentsForWrite = mode === 'pause_pilot' ? false : draftAllStudents.value

  if (mode !== 'pause_pilot') {
    if (!subjectsForWrite.length) {
      actionError.value = '请至少勾选一个学科（物理或语文）。'
      return
    }
    if (!allStudentsForWrite && !current.classroom_ids.length && !current.student_ids.length) {
      actionError.value = '须开启「全校学生」或先指定试点范围（班级/学生）。'
      return
    }
  }

  const confirmTitle = mode === 'start_pilot'
    ? '确认开启提问画像试行'
    : mode === 'adjust_scope'
      ? '确认保存试行范围变更'
      : '确认暂停提问画像试行'

  const confirmMessage = mode === 'pause_pilot'
    ? '暂停后学生端将不再采集新的提问画像记录（原有答疑对话不受影响），并保留当前学科与已有指定名单配置。确认暂停试行吗？'
    : `即将${mode === 'start_pilot' ? '开启试行' : '更新开放范围'}：学科为「${subjectsForWrite.join('、')}」，开放范围为「${describeTargetScope(allStudentsForWrite, current.classroom_ids.length, current.student_ids.length)}」。确认提交吗？`

  const opGen = generation()
  const opAdminId = auth.user?.id

  try {
    await ElMessageBox.confirm(confirmMessage, confirmTitle, {
      confirmButtonText: mode === 'pause_pilot' ? '确认暂停' : '确认提交',
      cancelButtonText: '取消',
      type: mode === 'pause_pilot' ? 'warning' : 'info',
    })
  } catch {
    return
  }

  if (!isSameAuthContext(opGen, opAdminId) || status.value !== current) {
    return
  }

  saving.value = true
  actionError.value = ''

  try {
    const updated = await updateQuestionProfileAdminConfig(
      {
        enabled: mode !== 'pause_pilot',
        all_students: allStudentsForWrite,
        subjects: subjectsForWrite,
        classroom_ids: [...current.classroom_ids],
        student_ids: [...current.student_ids],
        reason_code: mode,
      },
      current.etag,
    )
    if (!isSameAuthContext(opGen, opAdminId)) {
      clearState()
      return
    }
    status.value = updated
    syncDraftFromStatus(updated)
    conflictDetected.value = false
    ElMessage.success(
      mode === 'start_pilot'
        ? '提问画像试行已开启'
        : mode === 'adjust_scope'
          ? '试行范围已保存'
          : '提问画像试行已暂停',
    )
    await loadStatus({ preserveOnFailure: true })
  } catch (error) {
    if (!isSameAuthContext(opGen, opAdminId)) {
      clearState()
      return
    }
    const { message, isConflict } = classifyError(error, 'save')
    actionError.value = message
    conflictDetected.value = isConflict
  } finally {
    saving.value = false
  }
}

function handleAuthBoundaryStorage(event: StorageEvent) {
  if (event.key === GENERATION_KEY || event.key === AUTH_BOUNDARY_KEY) {
    clearState()
  }
}

function handleAuthBoundaryImmediate() {
  clearState()
}

watch(
  () => [auth.user?.id, auth.user?.role, auth.accessToken] as const,
  ([userId, role, token], [prevUserId, prevRole, prevToken]) => {
    if (userId !== prevUserId || role !== prevRole || token !== prevToken) {
      clearState()
      if (userId && role === 'admin' && token) {
        void loadStatus()
      }
    }
  },
)

onMounted(() => {
  window.addEventListener('storage', handleAuthBoundaryStorage)
  window.addEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.addEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
  if (isAdmin.value && auth.accessToken) {
    void loadStatus()
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('storage', handleAuthBoundaryStorage)
  window.removeEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.removeEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
  clearState()
})
</script>

<template>
  <section v-if="isAdmin" class="panel qp-pilot-panel" v-loading="loading && !status">
    <div class="panel-header panel-header--wrap">
      <div>
        <p class="eyebrow">Question Profile Pilot</p>
        <div class="qp-pilot-title-row">
          <h2>提问画像试行开关</h2>
          <span class="qp-pilot-trial-badge">试行版</span>
        </div>
      </div>
      <div class="toolbar">
        <button
          type="button"
          class="ghost-button"
          :disabled="loading || saving"
          @click="loadStatus()"
        >
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <p class="qp-pilot-disclaimer" role="note">
      {{ QUESTION_PROFILE_TRIAL_DISCLAIMER }}
    </p>

    <div v-if="loadError" class="qp-pilot-alert" role="alert">
      <p>{{ loadError }}</p>
      <button type="button" class="ghost-button" :disabled="loading" @click="loadStatus()">
        重试
      </button>
    </div>

    <p v-else-if="!status && loading" class="panel-subcopy" role="status">
      正在读取提问画像试行状态…
    </p>

    <template v-else-if="status">
      <div class="qp-pilot-summary" aria-label="提问画像试行状态总览">
        <div class="qp-pilot-summary-item">
          <span class="qp-pilot-summary-label">当前开关</span>
          <span
            :class="[
              'detail-chip',
              status.enabled ? 'detail-chip--success' : 'detail-chip--muted',
            ]"
          >
            {{ status.enabled ? '已开启' : '已关闭' }}
          </span>
        </div>
        <div class="qp-pilot-summary-item">
          <span class="qp-pilot-summary-label">开放范围</span>
          <strong class="qp-pilot-summary-value">{{ scopeSummaryLabel }}</strong>
        </div>
        <div class="qp-pilot-summary-item">
          <span class="qp-pilot-summary-label">已选学科</span>
          <strong class="qp-pilot-summary-value">{{ selectedSubjectsLabel }}</strong>
        </div>
        <div class="qp-pilot-summary-item">
          <span class="qp-pilot-summary-label">当前修订号</span>
          <strong class="qp-pilot-summary-value">revision {{ status.revision }}</strong>
        </div>
        <div class="qp-pilot-summary-item">
          <span class="qp-pilot-summary-label">最近更新时间（北京）</span>
          <strong class="qp-pilot-summary-value">{{ updatedAtLabel }}</strong>
        </div>
        <div class="qp-pilot-summary-item qp-pilot-summary-item--wide">
          <span class="qp-pilot-summary-label">运行状态</span>
          <span class="qp-pilot-summary-text">{{ workerSummaryLabel }}</span>
        </div>
      </div>

      <div class="qp-pilot-controls">
        <div class="qp-pilot-field">
          <span class="qp-pilot-field-label">试行学科（至少选一科才能开启）</span>
          <el-checkbox-group
            v-model="draftSubjects"
            :disabled="saving || loading || conflictDetected"
            aria-label="提问画像试行学科"
          >
            <el-checkbox
              v-for="subject in PILOT_SUBJECT_OPTIONS"
              :key="subject"
              :value="subject"
              :label="subject"
            />
          </el-checkbox-group>
        </div>

        <div class="qp-pilot-field">
          <label class="qp-pilot-switch-row">
            <span class="qp-pilot-field-label">开放范围：全校学生</span>
            <span class="qp-pilot-switch-control">
              <el-switch
                v-model="draftAllStudents"
                :disabled="saving || loading || conflictDetected"
                aria-label="向全校学生开放提问画像试行"
              />
              <span class="qp-pilot-switch-state">{{ draftAllStudents ? '已勾选全校' : '未勾选全校' }}</span>
            </span>
          </label>
          <p v-if="hasPreservedScope" class="panel-subcopy qp-pilot-preserved-note">
            保留已有指定范围（{{ preservedClassroomCount }} 班 / {{ preservedStudentCount }} 人）
          </p>
        </div>
      </div>

      <p v-if="validationHint" class="panel-subcopy qp-pilot-validation" role="status">
        {{ validationHint }}
      </p>

      <div v-if="actionError" class="qp-pilot-alert" role="alert">
        <p>{{ actionError }}</p>
        <button
          v-if="conflictDetected"
          type="button"
          class="ghost-button"
          :disabled="loading || saving"
          @click="loadStatus()"
        >
          立即刷新最新状态
        </button>
      </div>

      <div class="qp-pilot-actions">
        <template v-if="!status.enabled">
          <button
            type="button"
            class="primary-button"
            :disabled="saving || loading || conflictDetected || !canStartPilot"
            @click="submitConfig('start_pilot')"
          >
            {{ saving ? '提交中…' : '开启试行' }}
          </button>
        </template>
        <template v-else>
          <button
            type="button"
            class="primary-button"
            :disabled="saving || loading || conflictDetected || !canSaveRunningScope"
            @click="submitConfig('adjust_scope')"
          >
            {{ saving ? '保存中…' : '保存范围' }}
          </button>
          <button
            type="button"
            class="ghost-button ghost-button--danger"
            :disabled="saving || loading || conflictDetected"
            @click="submitConfig('pause_pilot')"
          >
            暂停试行
          </button>
        </template>
      </div>
    </template>
  </section>
</template>

<style scoped>
.qp-pilot-panel {
  min-width: 0;
}

.qp-pilot-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
}

.qp-pilot-title-row h2 {
  margin-right: 10px;
}

.qp-pilot-trial-badge {
  display: inline-block;
  padding: 2px 10px;
  border: 1px solid rgba(183, 93, 45, 0.36);
  border-radius: 999px;
  background: rgba(183, 93, 45, 0.1);
  color: var(--brand-2, #b75d2d);
  font-size: 12px;
  font-weight: 700;
  line-height: 1.5;
  white-space: nowrap;
}

.qp-pilot-disclaimer {
  margin: 0 0 14px;
  padding: 10px 12px;
  border: 1px solid rgba(183, 93, 45, 0.28);
  border-radius: 12px;
  background: rgba(183, 93, 45, 0.06);
  color: var(--ink, #202a26);
  font-size: 13px;
  line-height: 1.55;
}

.qp-pilot-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(168px, 1fr));
  grid-gap: 10px;
  margin-bottom: 16px;
}

.qp-pilot-summary-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  padding: 10px 12px;
  border: 1px solid var(--line, #dee4df);
  border-radius: 12px;
  background: var(--panel-strong, #f7f9f6);
  min-width: 0;
}

.qp-pilot-summary-item--wide {
  grid-column: 1 / -1;
}

.qp-pilot-summary-label {
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--muted, #5c6963);
}

.qp-pilot-summary-value,
.qp-pilot-summary-text {
  font-size: 14px;
  color: var(--ink, #202a26);
  line-height: 1.45;
  word-break: break-word;
}

.qp-pilot-controls {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  grid-gap: 14px;
  padding: 14px;
  border: 1px solid var(--line, #dee4df);
  border-radius: 14px;
  background: var(--panel-strong, #f7f9f6);
  margin-bottom: 14px;
}

.qp-pilot-field {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.qp-pilot-field-label {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink, #202a26);
}

.qp-pilot-switch-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
}

.qp-pilot-switch-row .qp-pilot-field-label {
  margin-bottom: 0;
  margin-right: 12px;
}

.qp-pilot-switch-control {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  min-width: 0;
}

.qp-pilot-switch-state {
  margin-left: 8px;
  font-size: 13px;
  color: var(--muted, #5c6963);
}

.qp-pilot-preserved-note {
  margin: 8px 0 0;
  font-size: 12.5px;
}

.qp-pilot-validation {
  margin: 0 0 12px;
  color: var(--brand-2, #b75d2d);
}

.qp-pilot-alert {
  margin: 0 0 14px;
  padding: 12px 14px;
  border: 1px solid rgba(185, 28, 28, 0.28);
  border-radius: 12px;
  background: rgba(254, 242, 242, 0.92);
  color: #991b1b;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
}

.qp-pilot-alert p {
  margin: 0 12px 0 0;
  font-size: 13.5px;
  line-height: 1.55;
}

.qp-pilot-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
}

.qp-pilot-actions button {
  margin-right: 10px;
  margin-bottom: 6px;
}

:global(.dark) .qp-pilot-disclaimer,
:global([data-theme="dark"]) .qp-pilot-disclaimer {
  border-color: #6b4b38;
  background: #2a211b;
  color: #f3e8e0;
}

:global(.dark) .qp-pilot-trial-badge,
:global([data-theme="dark"]) .qp-pilot-trial-badge {
  border-color: #8f5c3e;
  background: #3a291f;
  color: #f4b68c;
}

:global(.dark) .qp-pilot-alert,
:global([data-theme="dark"]) .qp-pilot-alert {
  border-color: rgba(248, 113, 113, 0.4);
  background: rgba(127, 29, 29, 0.32);
  color: #fecaca;
}

@media (max-width: 640px) {
  .qp-pilot-summary,
  .qp-pilot-controls {
    grid-template-columns: minmax(0, 1fr);
  }

  .qp-pilot-controls {
    padding: 12px;
  }

  .qp-pilot-switch-row {
    align-items: flex-start;
  }

  .qp-pilot-alert button {
    margin-top: 8px;
  }
}
</style>
