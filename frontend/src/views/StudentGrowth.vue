<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import QuestionProfileCard from '../components/QuestionProfileCard.vue'
import { useAuthStore } from '../stores/auth'
import {
  fetchIncentivePraises,
  fetchIncentiveReport,
  fetchIncentiveSummary,
  markIncentivePraisesRead,
  type IncentivePraise,
  type IncentiveReport,
  type IncentiveSummary,
} from '../utils/api'
import { AUTH_BOUNDARY_EVENT, SESSION_EXPIRED_EVENT } from '../utils/authSession'
import { toastError } from '../utils/notify'

const auth = useAuthStore()
const isStudent = computed(() => auth.user?.role === 'student')

const LEVEL_TITLES = ['好奇新芽', '提问学徒', '追问行者', '思路编织者', '推导能手', '独立解题人', '举一反三者', '思辨达人', '融会贯通者', '思维大师']
const period = ref<'week' | 'month'>('week')
const loading = ref(false)
const summary = ref<IncentiveSummary>({
  total_points: 0,
  level: 1,
  next_level_points: null,
  current_streak_days: 0,
  longest_streak_days: 0,
  badges: [],
  counters: {},
  has_unread_praise: false,
})
const report = ref<IncentiveReport | null>(null)
const praises = ref<IncentivePraise[]>([])

const levelTitle = computed(() => LEVEL_TITLES[Math.max(0, summary.value.level - 1)] || '思维成长者')
const progress = computed(() => {
  if (!summary.value.next_level_points) return 100
  const currentThreshold = [0, 50, 120, 250, 450, 700, 1000, 1400, 1900, 2500][
    Math.max(0, summary.value.level - 1)
  ] || 0
  return Math.min(
    100,
    Math.round(
      ((summary.value.total_points - currentThreshold) / (summary.value.next_level_points - currentThreshold)) * 100,
    ),
  )
})
const maxDailyPoints = computed(() => Math.max(1, ...(report.value?.daily_points.map((item) => item.points) || [1])))

async function load() {
  loading.value = true
  try {
    const [summaryData, reportData, praiseData] = await Promise.all([
      fetchIncentiveSummary(),
      fetchIncentiveReport(period.value),
      fetchIncentivePraises(),
    ])
    summary.value = summaryData
    report.value = reportData
    praises.value = praiseData
    if (summaryData.has_unread_praise) {
      summary.value = await markIncentivePraisesRead()
    }
  } catch (error) {
    console.error(error)
    toastError('成长记录加载失败')
  } finally {
    loading.value = false
  }
}

async function changePeriod(value: 'week' | 'month') {
  period.value = value
  await load()
}

function printReport() {
  window.print()
}

function resetGrowthState() {
  summary.value = {
    total_points: 0,
    level: 1,
    next_level_points: null,
    current_streak_days: 0,
    longest_streak_days: 0,
    badges: [],
    counters: {},
    has_unread_praise: false,
  }
  report.value = null
  praises.value = []
}

watch(
  () => [auth.user?.id, auth.user?.role] as const,
  ([userId, role], [prevId, prevRole]) => {
    if (userId !== prevId || role !== prevRole) {
      resetGrowthState()
      if (userId) {
        void load()
      }
    }
  },
)

onMounted(() => {
  window.addEventListener(AUTH_BOUNDARY_EVENT, resetGrowthState)
  window.addEventListener(SESSION_EXPIRED_EVENT, resetGrowthState)
  void load()
})

onBeforeUnmount(() => {
  window.removeEventListener(AUTH_BOUNDARY_EVENT, resetGrowthState)
  window.removeEventListener(SESSION_EXPIRED_EVENT, resetGrowthState)
})
</script>

<template>
  <section class="dashboard-stack growth-page">
    <p v-if="loading" class="panel-subcopy" role="status">成长记录加载中…</p>
    <section class="panel growth-hero">
      <div>
        <p class="eyebrow">Personal Growth</p>
        <h2>{{ levelTitle }} · L{{ summary.level }}</h2>
      </div>
      <div class="growth-score">
        <strong>{{ summary.total_points }}</strong>
        <span>成长积分</span>
      </div>
      <progress class="growth-progress" :value="progress" max="100" aria-label="成长进度"></progress>
      <div class="detail-chip-group">
        <span class="detail-chip">连续学习 {{ summary.current_streak_days }} 天</span>
        <span class="detail-chip">最长 {{ summary.longest_streak_days }} 天</span>
        <span class="detail-chip">下一等级 {{ summary.next_level_points ?? '已达最高级' }}</span>
      </div>
    </section>

    <QuestionProfileCard v-if="isStudent" />

    <section class="panel">
      <div class="panel-header">
        <div><p class="eyebrow">Badges</p><h2>徽章墙</h2></div>
      </div>
      <div v-if="summary.badges.length" class="badge-wall">
        <article v-for="badge in summary.badges" :key="badge" class="badge-card"><span>✦</span><strong>{{ badge }}</strong></article>
      </div>
      <p v-else class="panel-subcopy">继续跟随引导完成推导，第一枚徽章正在靠近。</p>
    </section>

    <section class="panel">
      <div class="panel-header panel-header--wrap">
        <div><p class="eyebrow">Growth Report</p><h2>成长报告</h2></div>
        <div class="growth-report-actions">
          <button type="button" class="ghost-button" @click="printReport">打印报告</button>
          <div class="history-tabs growth-period-tabs" role="tablist" aria-label="统计周期">
            <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': period === 'week' }" :aria-selected="period === 'week'" @click="changePeriod('week')">本周</button>
            <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': period === 'month' }" :aria-selected="period === 'month'" @click="changePeriod('month')">本月</button>
          </div>
        </div>
      </div>
      <p class="growth-narrative">{{ report?.narrative || '本期还没有足够的学习记录。' }}</p>
      <div class="metric-grid growth-metrics">
        <article class="metric-tile"><span>回应引导次数</span><strong>{{ report?.event_counts?.followup_answered ?? 0 }} 次</strong></article>
        <article class="metric-tile"><span>非兜底解决率</span><strong>{{ ((report?.early_resolve_rate || 0) * 100).toFixed(0) }}%</strong></article>
        <article class="metric-tile"><span>本期新增积分</span><strong>{{ report?.daily_points.reduce((sum, item) => sum + item.points, 0) || 0 }}</strong></article>
      </div>
      <div class="growth-chart" aria-label="每日成长积分">
        <div v-for="item in report?.daily_points || []" :key="item.date" class="growth-bar-item">
          <span class="growth-bar" :style="{ height: `${Math.max(8, (item.points / maxDailyPoints) * 120)}px` }"></span>
          <strong>{{ item.points }}</strong><small>{{ item.date.slice(5) }}</small>
        </div>
        <p v-if="!report?.daily_points.length" class="panel-subcopy">本期暂无积分曲线。</p>
      </div>
    </section>

    <section class="panel">
      <div class="panel-header"><div><p class="eyebrow">Teacher Praise</p><h2>老师的表扬</h2></div></div>
      <div class="table-like">
        <article v-for="item in praises" :key="item.id" class="table-row table-row-wrap">
          <div class="table-main"><strong>{{ item.teacher_name }}</strong><span>{{ item.content }}</span></div>
          <span class="detail-chip">+{{ item.points }} · {{ new Date(item.created_at).toLocaleDateString() }}</span>
        </article>
        <p v-if="!praises.length" class="panel-subcopy">暂无表扬记录。认真完成思考过程，本身就是值得肯定的成长。</p>
      </div>
    </section>
  </section>
</template>

<style scoped>
.growth-page { max-width: 1120px; margin: 0 auto; }

/* 面板卡去框线：白底 + 阴影分组，内容靠间距与底色分区 */
.growth-page .panel { border: 0; }

/* 进度条：细轨 + 墨色圆头填充（灰阶，与激励摘要环同语言） */
.growth-progress { width: 100%; height: 6px; appearance: none; border: 0; border-radius: 999px; overflow: hidden; background: rgba(24, 33, 47, 0.08); }
.growth-progress::-webkit-progress-bar { border-radius: 999px; background: rgba(24, 33, 47, 0.08); }
.growth-progress::-webkit-progress-value { border-radius: 999px; background: var(--brand); transition: width 400ms var(--ease-out-quart); }
.growth-progress::-moz-progress-bar { border-radius: 999px; background: var(--brand); }

.growth-score { display: flex; align-items: baseline; gap: 10px; }
.growth-score strong { font-size: clamp(2.6rem, 7vw, 5rem); line-height: 1; color: var(--ink); font-variant-numeric: tabular-nums; }
.growth-score span { color: var(--muted); font-size: 0.9rem; }

/* 徽章墙：透明无边框卡片，靠间距分组 */
.badge-wall { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
.badge-card { display: flex; align-items: center; gap: 10px; padding: 14px 16px; border: 0; border-radius: 14px; background: transparent; }
.badge-card span { color: var(--brand-2); font-size: 1.2rem; }
.badge-card strong { color: var(--ink); font-weight: 600; }

/* 报告叙述卡：偏蓝灰底（与激励摘要卡同底色语言），非旧绿 */
.growth-narrative { margin: 0; padding: 16px 18px; border-radius: 14px; background: rgba(96, 116, 148, 0.1); line-height: 1.75; color: var(--ink); }

/* 周期切换：M3 下划线 tab（history-tabs 全局样式）在面板头右侧，压窄 */
.growth-period-tabs { min-width: 200px; }
.growth-period-tabs .history-tab { min-height: 32px; }

.growth-metrics { margin: 18px 0; }
.growth-chart { min-height: 170px; display: flex; align-items: flex-end; gap: 12px; overflow-x: auto; padding: 18px 6px 0; }
.growth-bar-item { min-width: 42px; display: grid; justify-items: center; gap: 5px; }
.growth-bar-item strong { color: var(--ink); font-size: 0.8rem; }
.growth-bar-item small { color: var(--muted); font-size: 0.7rem; }
.growth-bar { width: 24px; border-radius: 8px 8px 3px 3px; background: linear-gradient(180deg, rgba(32, 36, 43, 0.45), var(--ink)); }
.growth-report-actions { display: flex; align-items: center; gap: 12px; }

@media (max-width: 700px) {
  .growth-chart { gap: 8px; }
  .growth-report-actions { flex-wrap: wrap; }
}
@media print {
  .growth-report-actions, :global(.app-sidebar), :global(.app-header) { display: none !important; }
  .growth-page { max-width: none; }
  .panel { break-inside: avoid; box-shadow: none; }
}
</style>