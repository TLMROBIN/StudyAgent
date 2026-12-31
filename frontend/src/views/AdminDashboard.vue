<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { confirmDialog, infoDialog, promptDialog, toastError, toastSuccess } from '../utils/notify'

import { renderRichText } from '../utils/richText'
import { useAuthStore } from '../stores/auth'
import SubjectAvailabilityPanel from '../components/SubjectAvailabilityPanel.vue'
import AdminQuestionProfilePilotCard from '../components/AdminQuestionProfilePilotCard.vue'
import MetricTile from '../components/MetricTile.vue'
import { buildSubjectPieModel } from '../utils/subjectPieChart'
import {
  api,
  archiveAdminNotification,
  createAdminNotification,
  fetchAdminNotifications,
  fetchStudentReflections,
  fetchTeacherIncentivePortraits,
  praiseStudent,
  type TeacherIncentivePortrait,
  type NotificationItem,
  updateAdminNotification,
} from '../utils/api'

interface OverviewData {
  total_questions: number
  resolved_rate: number
  average_turns: number
  by_subject: Array<{ subject: string; count: number }>
  has_assigned_classrooms?: boolean | null
}

interface UsageTrendSeries {
  name: string
  subject?: string | null
  data: number[]
}

interface UsageTrend {
  granularity: 'day' | 'week' | 'month'
  start_date: string
  end_date: string
  labels: string[]
  available_subjects: string[]
  series: UsageTrendSeries[]
}

interface ClassroomStat {
  classroom_label: string
  student_count: number
  total_conversations: number
  resolved_rate: number
  average_turns: number
}

interface StudentPortrait {
  student_id: number
  student_name: string
  login_account?: string | null
  classroom_label?: string | null
  total_conversations: number
  resolved_rate: number
  focus_subject?: string | null
  fallback_ratio: number
  last_active_at?: string | null
}

const authStore = useAuthStore()
const isAdmin = computed(() => authStore.user?.role === 'admin')
const isTeacher = computed(() => authStore.user?.role === 'teacher')
const overview = ref<OverviewData>({
  total_questions: 0,
  resolved_rate: 0,
  average_turns: 0,
  by_subject: [],
})
const classStats = ref<ClassroomStat[]>([])
const portraits = ref<StudentPortrait[]>([])
const incentivePortraits = ref<TeacherIncentivePortrait[]>([])
const notifications = ref<NotificationItem[]>([])
type DashboardSection = 'overview' | 'classes' | 'portraits' | 'incentives'
const sectionStates = reactive<Record<DashboardSection, { loading: boolean; loaded: boolean; error: string }>>({
  overview: { loading: true, loaded: false, error: '' },
  classes: { loading: true, loaded: false, error: '' },
  portraits: { loading: true, loaded: false, error: '' },
  incentives: { loading: true, loaded: false, error: '' },
})
const loading = computed(() => Object.values(sectionStates).some((state) => state.loading))
const teacherHasNoClassrooms = computed(() => isTeacher.value && overview.value.has_assigned_classrooms === false)
const showPersonalStats = computed(() => !isTeacher.value || (sectionStates.overview.loaded && !teacherHasNoClassrooms.value))
const sectionControllers = new Map<DashboardSection, AbortController>()
const trendLoading = ref(true)
const trendLoaded = ref(false)
const trendError = ref('')
let trendController: AbortController | undefined
let trendRequest = 0
let trendTimer: ReturnType<typeof setTimeout> | undefined
const notificationLoading = ref(false)
const notificationSaving = ref(false)
const editingNotificationId = ref<number | null>(null)
const notificationForm = ref({
  title: '',
  content: '',
})
const trendGranularity = ref<'day' | 'week' | 'month'>('day')
const selectedSubjects = ref<string[]>([])
const today = new Date()
const start = new Date(today)
start.setDate(today.getDate() - 29)
const trendDateRange = ref<[string, string]>([toDateValue(start), toDateValue(today)])
const trend = ref<UsageTrend>({
  granularity: 'day',
  start_date: trendDateRange.value[0],
  end_date: trendDateRange.value[1],
  labels: [],
  available_subjects: [],
  series: [],
})
const trendColors = ['#3d3d3d', '#db6b2c', '#2563eb', '#7c3aed', '#be123c', '#3d3d3d', '#b45309', '#0891b2', '#4b5563']
const subjectPieColors = ['#3d3d3d', '#db6b2c', '#2563eb', '#be123c', '#7c3aed', '#3d3d3d', '#b45309', '#0891b2']
const granularityOptions = [
  { label: '每日', value: 'day' },
  { label: '每周', value: 'week' },
  { label: '每月', value: 'month' },
]

function toDateValue(value: Date) {
  const year = value.getFullYear()
  const month = `${value.getMonth() + 1}`.padStart(2, '0')
  const day = `${value.getDate()}`.padStart(2, '0')
  return `${year}-${month}-${day}`
}

const chartModel = computed(() => {
  const labels = trend.value.labels
  const series = trend.value.series
  const width = 760
  const height = 280
  const padding = { top: 24, right: 24, bottom: 42, left: 44 }
  const plotWidth = width - padding.left - padding.right
  const plotHeight = height - padding.top - padding.bottom
  const maxValue = Math.max(1, ...series.flatMap((item) => item.data))
  const xFor = (index: number) => {
    if (labels.length <= 1) {
      return padding.left + plotWidth / 2
    }
    return padding.left + (index / (labels.length - 1)) * plotWidth
  }
  const yFor = (value: number) => padding.top + plotHeight - (value / maxValue) * plotHeight
  const labelStep = Math.max(1, Math.ceil(labels.length / 6))

  return {
    width,
    height,
    maxValue,
    grid: [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
      const value = Math.round(maxValue * (1 - ratio))
      return { y: padding.top + plotHeight * ratio, value }
    }),
    xLabels: labels
      .map((label, index) => ({ label, index, x: xFor(index) }))
      .filter((item, index) => index === 0 || index === labels.length - 1 || index % labelStep === 0),
    lines: series.map((item, seriesIndex) => {
      const points = item.data.map((value, index) => ({
        x: xFor(index),
        y: yFor(value),
        value,
        label: labels[index],
      }))
      return {
        ...item,
        color: trendColors[seriesIndex % trendColors.length],
        points,
        path: points.map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x} ${point.y}`).join(' '),
      }
    }),
  }
})

const subjectPieModel = computed(() => buildSubjectPieModel(overview.value.by_subject, { colors: subjectPieColors }))

function formatPercent(value: number) {
  return `${(value * 100).toFixed(1)}%`
}

function formatTime(value?: string | null) {
  if (!value) {
    return '-'
  }
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function resetNotificationForm() {
  editingNotificationId.value = null
  notificationForm.value = {
    title: '',
    content: '',
  }
}

function editNotification(item: NotificationItem) {
  editingNotificationId.value = item.id
  notificationForm.value = {
    title: item.title,
    content: item.content,
  }
}

async function loadNotifications() {
  notificationLoading.value = true
  try {
    notifications.value = await fetchAdminNotifications()
  } catch (error) {
    console.error(error)
    toastError('通知加载失败')
  } finally {
    notificationLoading.value = false
  }
}

async function submitNotification() {
  const title = notificationForm.value.title.trim()
  const content = notificationForm.value.content.trim()
  if (!title || !content) {
    toast('请填写通知标题和内容', 'info')
    return
  }
  if (Array.from(content).length > 20000) {
    toast('通知正文最多 20,000 字，请缩短后再发布', 'warning')
    return
  }
  notificationSaving.value = true
  try {
    if (editingNotificationId.value) {
      await updateAdminNotification(editingNotificationId.value, { title, content })
      toastSuccess('通知已更新')
    } else {
      await createAdminNotification({ title, content })
      toastSuccess('通知已发布')
    }
    resetNotificationForm()
    await loadNotifications()
  } catch (error) {
    console.error(error)
    toastError('通知保存失败')
  } finally {
    notificationSaving.value = false
  }
}

async function archiveNotification(item: NotificationItem) {
  if (item.is_archived) {
    return
  }
  notificationSaving.value = true
  try {
    await archiveAdminNotification(item.id)
    if (editingNotificationId.value === item.id) {
      resetNotificationForm()
    }
    await loadNotifications()
    toastSuccess('通知已归档')
  } catch (error) {
    console.error(error)
    toastError('通知归档失败')
  } finally {
    notificationSaving.value = false
  }
}

async function loadSection<T>(
  section: DashboardSection,
  fetchData: (signal: AbortSignal) => Promise<T>,
  applyData: (data: T) => void,
) {
  sectionControllers.get(section)?.abort()
  const controller = new AbortController()
  sectionControllers.set(section, controller)
  const state = sectionStates[section]
  state.loading = true
  state.error = ''
  try {
    const data = await fetchData(controller.signal)
    if (controller.signal.aborted || sectionControllers.get(section) !== controller) return
    applyData(data)
    state.loaded = true
  } catch (error) {
    if (controller.signal.aborted || sectionControllers.get(section) !== controller) return
    console.error(error)
    state.error = '加载失败，请重试。'
  } finally {
    if (sectionControllers.get(section) === controller) state.loading = false
  }
}

function loadOverview() {
  return loadSection('overview', async (signal) => (await api.get<OverviewData>('/stats/overview', { signal })).data,
    (data) => { overview.value = data })
}

function loadClasses() {
  return loadSection('classes', async (signal) => (await api.get<ClassroomStat[]>('/stats/classes', { signal })).data,
    (data) => { classStats.value = data })
}

function loadPortraits() {
  return loadSection('portraits', async (signal) => (await api.get<StudentPortrait[]>('/stats/portraits', {
    params: { limit: 12 }, signal,
  })).data, (data) => { portraits.value = data })
}

function loadIncentives() {
  return loadSection('incentives', (signal) => fetchTeacherIncentivePortraits(undefined, signal),
    (data) => { incentivePortraits.value = data })
}

async function loadDashboard() {
  await Promise.all([loadOverview(), loadClasses(), loadPortraits(), loadIncentives()])
}

async function sendPraise(item: TeacherIncentivePortrait) {
  const praise = await promptDialog({
    title: '过程性表扬',
    message: `请描述 ${item.student_name} 做得好的思考过程。`,
    confirmText: '发表扬',
    placeholder: '例如：你今天能主动检查条件并修正思路，这种认真推理很可贵。',
    validate: (value) => (value || '').trim().length >= 5 || '请至少写 5 个字',
  })
  if (praise === null) {
    return
  }
  try {
    await praiseStudent(item.student_id, praise.trim())
    toastSuccess('表扬已发送')
    await loadIncentives()
  } catch (error) {
    console.error(error)
  }
}

async function showReflections(item: TeacherIncentivePortrait) {
  try {
    const page = await fetchStudentReflections(item.student_id)
    const content = page.items.length
      ? page.items.map((entry) => `${entry.subject || '未分类'} · ${new Date(entry.created_at).toLocaleDateString()}\n${entry.reflection}`).join('\n\n')
      : '这位学生还没有提交反思。'
    await infoDialog({
      title: `${item.student_name}的学习反思`,
      message: content,
      confirmText: '关闭',
    })
  } catch (error) {
    console.error(error)
    toastError('反思记录加载失败')
  }
}

async function loadTrend() {
  clearTimeout(trendTimer)
  trendController?.abort()
  const controller = new AbortController()
  trendController = controller
  const request = ++trendRequest
  trendLoading.value = true
  trendError.value = ''
  try {
    const params = new URLSearchParams()
    params.set('granularity', trendGranularity.value)
    const [startDate, endDate] = trendDateRange.value || []
    if (startDate) {
      params.set('start_date', startDate)
    }
    if (endDate) {
      params.set('end_date', endDate)
    }
    selectedSubjects.value.forEach((subject) => params.append('subjects', subject))
    const { data } = await api.get<UsageTrend>('/stats/usage-trend', { params, signal: controller.signal })
    if (controller.signal.aborted || request !== trendRequest) return
    trend.value = data
    trendLoaded.value = true
  } catch (error) {
    if (controller.signal.aborted || request !== trendRequest) return
    console.error(error)
    trendError.value = '趋势数据加载失败，请重试。'
  } finally {
    if (request === trendRequest) trendLoading.value = false
  }
}

async function exportStats() {
  try {
    const { data } = await api.get('/stats/export', {
      params: { format: 'xlsx' },
      responseType: 'blob',
    })
    const url = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = url
    link.download = `studyagent-stats-${Date.now()}.xlsx`
    link.click()
    URL.revokeObjectURL(url)
  } catch (error) {
    console.error(error)
    toastError('导出失败')
  }
}

function refreshDashboard() {
  void loadDashboard()
  void loadTrend()
}

watch([trendGranularity, selectedSubjects, trendDateRange], () => {
  ++trendRequest
  trendController?.abort()
  clearTimeout(trendTimer)
  trendLoading.value = true
  trendTimer = setTimeout(() => { void loadTrend() }, 250)
}, { deep: true })

onBeforeUnmount(() => {
  clearTimeout(trendTimer)
  ++trendRequest
  trendController?.abort()
  sectionControllers.forEach((controller) => controller.abort())
})

onMounted(() => {
  refreshDashboard()
  if (isAdmin.value) void loadNotifications()
})
</script>

<template>
  <section class="dashboard-stack">
    <div class="panel-header">
      <div>
        <p class="eyebrow">Admin Metrics</p>
        <h2>全校答疑概览</h2>
      </div>
      <div class="toolbar">
        <button class="ghost-button" :disabled="loading" @click="refreshDashboard">刷新</button>
        <button class="primary-button" @click="exportStats">导出统计</button>
      </div>
    </div>
    <SubjectAvailabilityPanel v-if="isAdmin" />
    <AdminQuestionProfilePilotCard v-if="isAdmin" />
    <section v-if="isAdmin" class="panel notification-admin-panel">
      <div class="panel-header panel-header--wrap">
        <div>
          <p class="eyebrow">School Notice</p>
          <h2>通知管理</h2>
        </div>
        <button v-if="editingNotificationId" class="ghost-button" :disabled="notificationSaving" @click="resetNotificationForm">
          取消编辑
        </button>
      </div>
      <div class="notification-admin-grid">
        <form class="notification-form" @submit.prevent="submitNotification">
          <input
            v-model="notificationForm.title"
            class="input"
            maxlength="80"
            placeholder="通知标题"
            :disabled="notificationSaving"
          />
          <textarea
            v-model="notificationForm.content"
            class="textarea"
            rows="8"
            placeholder="通知内容（支持 Markdown）"
            :disabled="notificationSaving"
          ></textarea>
          <p class="panel-subcopy" aria-live="polite">{{ Array.from(notificationForm.content.trim()).length }} / 20,000 字。支持标题、加粗、列表、链接、表格和代码块；超限时不会发布。</p>
          <details v-if="notificationForm.content" class="notification-preview">
            <summary>预览通知</summary>
            <div class="message-body notification-body" v-html="renderRichText(notificationForm.content)"></div>
          </details>
          <div class="row-actions">
            <button class="primary-button" :disabled="notificationSaving" type="submit">
              {{ editingNotificationId ? '保存修改' : '发布通知' }}
            </button>
          </div>
        </form>
        <div v-if="!notificationLoading" class="table-like notification-list">
          <article v-for="item in notifications" :key="item.id" class="table-row table-row-wrap notification-row">
            <div class="table-main table-main--grow">
              <strong>{{ item.title }}</strong>
              <div class="message-body notification-body" v-html="renderRichText(item.content)"></div>
            </div>
            <div class="detail-chip-group">
              <span :class="['detail-chip', { 'detail-chip--muted': item.is_archived }]">
                {{ item.is_archived ? '已归档' : '显示中' }}
              </span>
              <span class="detail-chip">发布 {{ formatTime(item.created_at) }}</span>
            </div>
            <div class="row-actions">
              <button class="ghost-button" :disabled="notificationSaving" @click="editNotification(item)">编辑</button>
              <button
                class="ghost-button ghost-button--danger"
                :disabled="notificationSaving || item.is_archived"
                @click="archiveNotification(item)"
              >
                归档
              </button>
            </div>
          </article>
          <p v-if="!notifications.length" class="panel-subcopy">暂无通知。</p>
        </div>
      </div>
    </section>
    <p v-if="sectionStates.overview.error" class="panel-subcopy" role="alert">
      概览{{ sectionStates.overview.error }}
      <button class="ghost-button" :disabled="sectionStates.overview.loading" @click="loadOverview">重试</button>
    </p>
    <p v-else-if="!sectionStates.overview.loaded" class="panel-subcopy" role="status">概览加载中…</p>
    <div v-if="sectionStates.overview.loaded" class="metric-grid">
      <MetricTile label="累计提问" :value="overview.total_questions" hint="学生所有会话累计" />
      <MetricTile label="已解决率" :value="`${(overview.resolved_rate * 100).toFixed(1)}%`" hint="学生主动标记完成" />
      <MetricTile label="平均轮次" :value="overview.average_turns" hint="反映引导深度" />
    </div>
    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Subject Mix</p>
          <h2>学科分布</h2>
        </div>
      </div>
      <p v-if="!sectionStates.overview.loaded" class="panel-subcopy" role="status">
        {{ sectionStates.overview.error ? '学科分布加载失败，请重试概览。' : '学科分布加载中…' }}
      </p>
      <div v-else class="subject-pie">
        <svg
          v-if="subjectPieModel.slices.length"
          class="subject-pie-svg"
          :viewBox="`0 0 ${subjectPieModel.width} ${subjectPieModel.height}`"
          role="img"
          aria-label="提问学科百分比饼图"
        >
          <g>
            <path
              v-for="slice in subjectPieModel.slices"
              :key="slice.subject"
              class="subject-pie-slice"
              :d="slice.path"
              :fill="slice.color"
            >
              <title>{{ slice.label }}</title>
            </path>
          </g>
          <circle
            class="subject-pie-core"
            :cx="subjectPieModel.centerX"
            :cy="subjectPieModel.centerY"
            :r="subjectPieModel.radius * 0.48"
          />
          <text class="subject-pie-total" :x="subjectPieModel.centerX" :y="subjectPieModel.centerY - 4" text-anchor="middle">
            {{ subjectPieModel.total }}
          </text>
          <text class="subject-pie-total-label" :x="subjectPieModel.centerX" :y="subjectPieModel.centerY + 18" text-anchor="middle">
            次提问
          </text>
          <g v-for="slice in subjectPieModel.slices" :key="`${slice.subject}-label`" class="subject-pie-label">
            <line :x1="slice.lineStartX" :y1="slice.lineStartY" :x2="slice.lineEndX" :y2="slice.lineEndY" :stroke="slice.color" />
            <circle :cx="slice.lineStartX" :cy="slice.lineStartY" r="3" :fill="slice.color" />
            <text :x="slice.labelX" :y="slice.labelY" :text-anchor="slice.textAnchor">
              {{ slice.label }}
            </text>
          </g>
        </svg>
        <p v-else class="panel-subcopy">暂无学科分布数据。</p>
      </div>
    </section>
    <section class="panel">
      <div class="panel-header panel-header--wrap">
        <div>
          <p class="eyebrow">Usage Trend</p>
          <h2>使用次数变化</h2>
        </div>
        <div class="trend-controls">
          <span class="trend-granularity" role="group" aria-label="统计粒度">
            <button
              v-for="option in granularityOptions"
              :key="option.value"
              type="button"
              :class="trendGranularity === option.value ? 'primary-button' : 'ghost-button'"
              :aria-pressed="trendGranularity === option.value"
              @click="trendGranularity = option.value"
            >{{ option.label }}</button>
          </span>
          <input
            v-model="trendDateRange[0]"
            class="trend-date-input"
            type="date"
            aria-label="开始日期"
          />
          <span class="trend-date-separator" aria-hidden="true">至</span>
          <input
            v-model="trendDateRange[1]"
            class="trend-date-input"
            type="date"
            aria-label="结束日期"
          />
        </div>
      </div>
      <div class="trend-subjects">
        <span>学科</span>
        <span class="trend-subject-picker" role="group" aria-label="选择学科">
          <label v-for="subject in trend.available_subjects" :key="subject" class="checkbox-label-inline">
            <input v-model="selectedSubjects" type="checkbox" :value="subject" />
            {{ subject }}
          </label>
        </span>
      </div>
      <p v-if="trendError" class="panel-subcopy" role="alert">
        {{ trendError }}
        <button class="ghost-button" :disabled="trendLoading" @click="loadTrend">重试</button>
      </p>
      <div v-if="!trendLoading" class="trend-chart">
        <svg
          v-if="trend.labels.length"
          class="trend-svg"
          :viewBox="`0 0 ${chartModel.width} ${chartModel.height}`"
          role="img"
          aria-label="使用次数折线图"
        >
          <g class="trend-grid">
            <g v-for="line in chartModel.grid" :key="line.y">
              <line x1="44" x2="736" :y1="line.y" :y2="line.y" />
              <text x="32" :y="line.y + 4" text-anchor="end">{{ line.value }}</text>
            </g>
          </g>
          <g class="trend-axis">
            <text v-for="item in chartModel.xLabels" :key="`${item.label}-${item.index}`" :x="item.x" y="266" text-anchor="middle">
              {{ item.label }}
            </text>
          </g>
          <g v-for="line in chartModel.lines" :key="line.name">
            <path class="trend-line" :d="line.path" :stroke="line.color" />
            <circle
              v-for="point in line.points"
              :key="`${line.name}-${point.label}`"
              class="trend-point"
              :cx="point.x"
              :cy="point.y"
              r="4"
              :fill="line.color"
            >
              <title>{{ line.name }} · {{ point.label }}：{{ point.value }}</title>
            </circle>
          </g>
        </svg>
        <p v-else-if="!trendLoading && trendLoaded && !trendError" class="panel-subcopy">当前范围暂无使用数据。</p>
        <p v-else-if="trendLoading" class="panel-subcopy" role="status">趋势加载中…</p>
      </div>
      <div class="trend-legend">
        <span v-for="line in chartModel.lines" :key="line.name" class="trend-legend-item">
          <i :style="{ background: line.color }"></i>
          {{ line.name }}
        </span>
      </div>
    </section>
    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Classroom View</p>
          <h2>班级统计</h2>
        </div>
      </div>
      <p v-if="sectionStates.classes.error" class="panel-subcopy" role="alert">
        班级统计{{ sectionStates.classes.error }}
        <button class="ghost-button" :disabled="sectionStates.classes.loading" @click="loadClasses">重试</button>
      </p>
      <p v-else-if="!sectionStates.classes.loaded" class="panel-subcopy" role="status">班级统计加载中…</p>
      <div class="table-like">
        <article v-for="item in classStats" :key="item.classroom_label" class="table-row table-row-wrap">
          <div class="table-main">
            <strong>{{ item.classroom_label }}</strong>
            <span>{{ item.student_count }} 名学生</span>
          </div>
          <div class="detail-chip-group">
            <span class="detail-chip">会话 {{ item.total_conversations }}</span>
            <span class="detail-chip">解决率 {{ formatPercent(item.resolved_rate) }}</span>
            <span class="detail-chip">平均轮次 {{ item.average_turns }}</span>
          </div>
        </article>
        <p v-if="sectionStates.classes.loaded && !sectionStates.classes.loading && !sectionStates.classes.error && !classStats.length" class="panel-subcopy">暂无班级统计数据。</p>
      </div>
    </section>
    <p v-if="teacherHasNoClassrooms" class="panel-subcopy" role="status">
      暂无任教班级授权。分配班级后，将显示对应学生的个人统计。
    </p>
    <section v-if="showPersonalStats" class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Learning Participation</p>
          <h2>班级学习参与度</h2>
        </div>
      </div>
      <p v-if="sectionStates.incentives.error" class="panel-subcopy" role="alert">
        班级学习参与度{{ sectionStates.incentives.error }}
        <button class="ghost-button" :disabled="sectionStates.incentives.loading" @click="loadIncentives">重试</button>
      </p>
      <p v-else-if="!sectionStates.incentives.loaded" class="panel-subcopy" role="status">班级学习参与度加载中…</p>
      <div class="table-like">
        <article v-for="item in incentivePortraits.slice(0, 50)" :key="item.student_id" class="table-row table-row-wrap">
          <div class="table-main">
            <strong>{{ item.student_name }}</strong>
            <span>{{ item.classroom_label || '未分班' }}</span>
          </div>
          <div class="detail-chip-group">
            <span class="detail-chip">L{{ item.level }} · {{ item.total_points }} 分</span>
            <span class="detail-chip">连续 {{ item.current_streak_days }} 天</span>
            <span class="detail-chip">本周学习 {{ item.weekly_learning_days }} 天</span>
            <span class="detail-chip">本周跟随 {{ item.weekly_followups }}</span>
            <span class="detail-chip">质量解决 {{ item.quality_resolves }}</span>
          </div>
          <div class="row-actions">
            <button class="ghost-button" @click="showReflections(item)">看反思</button>
            <button class="primary-button" @click="sendPraise(item)">发表扬</button>
          </div>
        </article>
        <p v-if="sectionStates.incentives.loaded && !sectionStates.incentives.loading && !sectionStates.incentives.error && !incentivePortraits.length" class="panel-subcopy">激励机制尚未启用或暂无学习记录。</p>
      </div>
    </section>
    <section v-if="showPersonalStats" class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Student Portraits</p>
          <h2>学生画像</h2>
        </div>
      </div>
      <p v-if="sectionStates.portraits.error" class="panel-subcopy" role="alert">
        学生画像{{ sectionStates.portraits.error }}
        <button class="ghost-button" :disabled="sectionStates.portraits.loading" @click="loadPortraits">重试</button>
      </p>
      <p v-else-if="!sectionStates.portraits.loaded" class="panel-subcopy" role="status">学生画像加载中…</p>
      <div class="table-like">
        <article v-for="item in portraits" :key="item.student_id" class="table-row table-row-wrap">
          <div class="table-main">
            <strong>{{ item.student_name }}</strong>
            <span>{{ item.classroom_label || '未分班' }} · {{ item.login_account || '-' }}</span>
          </div>
          <div class="detail-chip-group">
            <span class="detail-chip">会话 {{ item.total_conversations }}</span>
            <span class="detail-chip">解决率 {{ formatPercent(item.resolved_rate) }}</span>
            <span class="detail-chip">关注学科 {{ item.focus_subject || '-' }}</span>
            <span class="detail-chip">兜底占比 {{ formatPercent(item.fallback_ratio) }}</span>
            <span class="detail-chip">最近活跃 {{ formatTime(item.last_active_at) }}</span>
          </div>
        </article>
        <p v-if="sectionStates.portraits.loaded && !sectionStates.portraits.loading && !sectionStates.portraits.error && !portraits.length" class="panel-subcopy">暂无学生画像数据。</p>
      </div>
    </section>
  </section>
</template>

<style scoped>
.trend-granularity {
  display: inline-flex;
  gap: 8px;
}

.trend-date-input {
  min-height: 36px;
  padding: 5px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
}

.trend-date-separator {
  color: var(--muted);
  align-self: center;
}

.trend-subject-picker {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 8px 14px;
}
</style>
