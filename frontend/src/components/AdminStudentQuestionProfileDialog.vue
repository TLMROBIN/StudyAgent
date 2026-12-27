<script setup lang="ts">
import axios from 'axios'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useAuthStore } from '../stores/auth'
import { fetchAdminStudentQuestionProfileSummary, type AdminQuestionProfileSummary } from '../utils/api'
import {
  AUTH_BOUNDARY_EVENT,
  AUTH_BOUNDARY_KEY,
  generation,
  GENERATION_KEY,
  SESSION_EXPIRED_EVENT,
} from '../utils/authSession'
import {
  DEFAULT_PILOT_SUBJECTS,
  formatActionLabel,
  formatCampusTime,
  formatObservationComparison,
  formatObservationCounts,
  formatSummaryWindowMeta,
  QUESTION_PROFILE_TRIAL_DISCLAIMER,
} from '../utils/questionProfile'

export interface AdminProfileStudentTarget {
  id: number
  username: string
  full_name: string
  grade_label?: string | null
  classroom_label?: string | null
}

const props = defineProps<{
  visible: boolean
  student: AdminProfileStudentTarget | null
}>()

const emit = defineEmits<{
  (event: 'update:visible', value: boolean): void
}>()

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.role === 'admin')
const activeSubject = ref<string>(DEFAULT_PILOT_SUBJECTS[0])
const loading = ref(false)
const errorMessage = ref('')
const canRetry = ref(false)
const summary = ref<AdminQuestionProfileSummary | null>(null)

let activeController: AbortController | null = null
let requestEpoch = 0

const dialogOpen = computed({
  get: () => props.visible && isAdmin.value && Boolean(props.student),
  set: (value: boolean) => {
    if (!value) {
      clearView()
    }
    emit('update:visible', value)
  },
})

const dialogTitle = computed(() => (
  props.student ? `学生提问画像（只读）· ${props.student.full_name}` : '学生提问画像（只读）'
))

const studentSubtitle = computed(() => {
  if (!props.student) return ''
  const parts = [props.student.grade_label, props.student.classroom_label, props.student.username]
    .filter((item): item is string => Boolean(item && item.trim()))
  return parts.join(' · ')
})

const windowMetaText = computed(() => (
  summary.value ? formatSummaryWindowMeta(summary.value, activeSubject.value, 'admin') : ''
))

function abortRequest() {
  activeController?.abort()
  activeController = null
}

function clearView() {
  requestEpoch += 1
  abortRequest()
  loading.value = false
  errorMessage.value = ''
  canRetry.value = false
  summary.value = null
}

function extractHttpStatus(error: unknown): number | null {
  if (axios.isAxiosError(error)) {
    return error.response?.status ?? null
  }
  return null
}

function isSameLoadContext(
  opEpoch: number,
  opGen: string,
  opAdminId: number | undefined,
  studentId: number,
  subject: string,
): boolean {
  return opEpoch === requestEpoch
    && generation() === opGen
    && auth.user?.id === opAdminId
    && auth.user?.role === 'admin'
    && props.visible
    && props.student?.id === studentId
    && activeSubject.value === subject
}

async function loadSummary() {
  if (!isAdmin.value || !auth.accessToken || !props.visible || !props.student?.id) {
    clearView()
    return
  }
  const targetStudentId = props.student.id
  const targetSubject = activeSubject.value
  const opEpoch = ++requestEpoch
  const opGen = generation()
  const opAdminId = auth.user?.id

  abortRequest()
  const controller = new AbortController()
  activeController = controller
  loading.value = true
  errorMessage.value = ''
  canRetry.value = false
  // Always clear prior student/subject data before loading so failures never leak stale data.
  summary.value = null

  try {
    const data = await fetchAdminStudentQuestionProfileSummary(targetStudentId, targetSubject, controller.signal)
    if (!isSameLoadContext(opEpoch, opGen, opAdminId, targetStudentId, targetSubject)) {
      return
    }
    summary.value = data
  } catch (error) {
    if (
      !isSameLoadContext(opEpoch, opGen, opAdminId, targetStudentId, targetSubject)
      || controller.signal.aborted
    ) {
      return
    }
    summary.value = null
    const status = extractHttpStatus(error)
    if (status === 403) {
      errorMessage.value = '该学生尚未授权新版提问画像试行，或当前无权限查看摘要。'
      canRetry.value = false
    } else if (status === 404) {
      errorMessage.value = '未找到该学生的提问画像记录，或学生未纳入当前试行范围。'
      canRetry.value = false
    } else {
      errorMessage.value = '学生提问画像加载失败，请稍后重试。'
      canRetry.value = true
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

function selectSubject(subject: string) {
  if (subject === activeSubject.value) return
  activeSubject.value = subject
  void loadSummary()
}

function handleAuthBoundaryStorage(event: StorageEvent) {
  if (event.key === GENERATION_KEY || event.key === AUTH_BOUNDARY_KEY) {
    clearView()
    emit('update:visible', false)
  }
}

function handleAuthBoundaryImmediate() {
  clearView()
  emit('update:visible', false)
}

watch(
  () => [props.visible, props.student?.id] as const,
  ([visible, studentId], [, prevStudentId]) => {
    if (!visible || !studentId || !isAdmin.value) {
      clearView()
      return
    }
    if (studentId !== prevStudentId) {
      activeSubject.value = DEFAULT_PILOT_SUBJECTS[0]
    }
    void loadSummary()
  },
)

watch(
  () => [auth.user?.id, auth.user?.role, auth.accessToken] as const,
  ([userId, role, token], [prevUserId, prevRole, prevToken]) => {
    if (userId !== prevUserId || role !== prevRole || token !== prevToken) {
      clearView()
      if (!userId || role !== 'admin' || !token) {
        emit('update:visible', false)
      }
    }
  },
)

onMounted(() => {
  window.addEventListener('storage', handleAuthBoundaryStorage)
  window.addEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.addEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
})

onBeforeUnmount(() => {
  window.removeEventListener('storage', handleAuthBoundaryStorage)
  window.removeEventListener(AUTH_BOUNDARY_EVENT, handleAuthBoundaryImmediate)
  window.removeEventListener(SESSION_EXPIRED_EVENT, handleAuthBoundaryImmediate)
  clearView()
})
</script>

<template>
  <el-dialog
    v-model="dialogOpen"
    :title="dialogTitle"
    width="min(94vw, 620px)"
    class="admin-qp-dialog"
    align-center
    append-to-body
    @close="clearView"
  >
    <div v-if="student" class="admin-qp-stack">
      <div class="admin-qp-head">
        <div class="admin-qp-student">
          <strong>{{ student.full_name }}</strong>
          <span v-if="studentSubtitle" class="admin-qp-sub">{{ studentSubtitle }}</span>
        </div>
        <button type="button" class="ghost-button admin-qp-btn" :disabled="loading" @click="loadSummary">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>

      <p class="admin-qp-disclaimer" role="note">
        {{ QUESTION_PROFILE_TRIAL_DISCLAIMER }} 仅展示近 28 天提问摘要，不含原对话、逐条证据与个人反馈，不作为成绩或评价依据。
      </p>

      <div class="admin-qp-tabs" role="tablist" aria-label="管理员查看学科切换">
        <button
          v-for="subj in DEFAULT_PILOT_SUBJECTS"
          :key="subj"
          type="button"
          role="tab"
          :aria-selected="activeSubject === subj"
          :class="['admin-qp-tab', { 'admin-qp-tab--active': activeSubject === subj }]"
          @click="selectSubject(subj)"
        >
          {{ subj }}
        </button>
      </div>

      <div v-if="loading" class="admin-qp-muted" role="status">
        正在加载「{{ activeSubject }}」提问画像摘要…
      </div>

      <div v-else-if="errorMessage" class="admin-qp-alert" role="alert">
        <p>{{ errorMessage }}</p>
        <button v-if="canRetry" type="button" class="ghost-button admin-qp-btn" @click="loadSummary">
          重新加载
        </button>
      </div>

      <template v-else-if="summary">
        <div v-if="summary.status === 'disabled'" class="admin-qp-muted">
          该学生当前未开启新版提问画像，或当前试行范围未开放，暂不可查看摘要。
        </div>

        <div v-else-if="summary.status === 'no_evidence'" class="admin-qp-muted">
          该学科近 {{ summary.window_days }} 天暂无可核对的新提问记录。
        </div>

        <div v-else-if="summary.status === 'collecting'" class="admin-qp-muted">
          正在积累提问，记录足够后会自动更新。
        </div>

        <template v-else-if="summary.status === 'ready'">
          <p class="admin-qp-meta">{{ windowMetaText }}</p>

          <div v-if="summary.observations.length" class="admin-qp-observations">
            <article
              v-for="(obs, idx) in summary.observations"
              :key="`${obs.action}-${idx}`"
              class="admin-qp-card"
            >
              <p class="admin-qp-desc">{{ obs.description }}</p>
              <div class="detail-chip-group">
                <span class="detail-chip">{{ formatActionLabel(obs.action) }}</span>
                <span class="detail-chip">{{ formatObservationCounts(obs).supportLabel }}</span>
                <span class="detail-chip">{{ formatObservationCounts(obs).sourceLabel }}</span>
                <span v-if="obs.after_hint === true" class="detail-chip admin-qp-chip-hint">
                  提示后出现（非独立理解）
                </span>
              </div>
              <p v-if="obs.comparison" class="admin-qp-footnote">
                {{ formatObservationComparison(obs) }}
              </p>
            </article>
          </div>
          <p v-else class="admin-qp-muted">
            正在积累提问，记录足够后会自动更新。
          </p>
        </template>

        <p v-if="summary.coverage_truncated" class="admin-qp-footnote">
          说明：近四周记录较多，当前摘要仅按近四周最近 120 条记录统计。
        </p>
        <p v-if="summary.records_may_be_incomplete" class="admin-qp-footnote">
          说明：部分记录可能因排队或重试限制未能生成，仅供概览参考。
        </p>
        <p v-if="summary.updated_at" class="admin-qp-footnote">
          最近更新时间：{{ formatCampusTime(summary.updated_at) }}
        </p>
      </template>
    </div>

    <template #footer>
      <div class="admin-qp-footer">
        <button type="button" class="ghost-button admin-qp-btn" @click="dialogOpen = false">关闭</button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.admin-qp-stack,
.admin-qp-observations {
  display: grid;
  gap: 12px;
  min-width: 0;
}

.admin-qp-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.admin-qp-student {
  display: grid;
  gap: 3px;
  min-width: 0;
}

.admin-qp-sub,
.admin-qp-meta,
.admin-qp-footnote {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.55;
  word-break: break-word;
}

.admin-qp-disclaimer {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid rgba(183, 93, 45, 0.28);
  border-radius: 12px;
  background: rgba(183, 93, 45, 0.06);
  color: var(--ink);
  font-size: 13px;
  line-height: 1.55;
}

.admin-qp-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.admin-qp-tab,
.admin-qp-btn {
  min-height: 44px;
  padding: 8px 14px;
  border-radius: 12px;
  cursor: pointer;
}

.admin-qp-tab {
  border: 1px solid var(--line);
  background: var(--panel-strong);
  color: var(--ink);
  font-weight: 500;
}

.admin-qp-tab--active {
  border-color: var(--brand);
  background: rgba(15, 118, 110, 0.12);
  color: var(--brand);
  font-weight: 700;
}

.admin-qp-tab:focus-visible,
.admin-qp-btn:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.admin-qp-muted,
.admin-qp-alert,
.admin-qp-card {
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel-strong);
  display: grid;
  gap: 10px;
  min-width: 0;
}

.admin-qp-muted {
  color: var(--muted);
  line-height: 1.6;
}

.admin-qp-alert {
  border-color: rgba(185, 28, 28, 0.28);
  background: rgba(254, 242, 242, 0.9);
  color: #991b1b;
  justify-items: start;
}

.admin-qp-alert p,
.admin-qp-desc {
  margin: 0;
  line-height: 1.65;
  word-break: break-word;
}

.admin-qp-desc {
  color: var(--ink);
}

.admin-qp-chip-hint {
  border-color: rgba(183, 93, 45, 0.35);
  background: rgba(183, 93, 45, 0.08);
  color: var(--brand-2);
}

.admin-qp-footer {
  display: flex;
  justify-content: flex-end;
}

:global(.admin-qp-dialog) {
  max-height: 90dvh;
  height: auto;
  align-self: center;
  display: flex;
  flex-direction: column;
  margin: auto !important;
}

:global(.admin-qp-dialog .el-dialog__body) {
  overflow-y: auto;
  min-height: 0;
  padding-block: 12px 16px;
}

:global(.admin-qp-dialog .el-dialog__footer) {
  border-top: 1px solid var(--line);
  padding-top: 12px;
}
</style>
