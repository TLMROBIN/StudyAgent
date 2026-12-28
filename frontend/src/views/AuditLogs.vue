<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { api } from '../utils/api'
import { toastError } from '../utils/notify'

interface AuditLogRow {
  id: number
  actor_id?: number | null
  actor_name?: string | null
  action: string
  target_type: string
  target_id?: string | null
  result: string
  ip_address?: string | null
  detail: Record<string, unknown>
  created_at: string
}

const filters = reactive({
  action: '',
  result: '',
  limit: 100,
})
const logs = ref<AuditLogRow[]>([])
const loading = ref(false)

const actionOptions = computed(() => Array.from(new Set(logs.value.map((item) => item.action))).sort())

async function loadLogs() {
  loading.value = true
  try {
    const params: Record<string, string | number> = { limit: filters.limit }
    if (filters.action) {
      params.action = filters.action
    }
    if (filters.result) {
      params.result = filters.result
    }
    const { data } = await api.get<AuditLogRow[]>('/admin/audit-logs', { params })
    logs.value = data
  } catch (error) {
    console.error(error)
    toastError('审计日志加载失败')
  } finally {
    loading.value = false
  }
}

function formatDetail(detail: Record<string, unknown>) {
  return JSON.stringify(detail, null, 2)
}

function formatTime(value: string) {
  return new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })
}

onMounted(loadLogs)
</script>

<template>
  <section class="dashboard-stack">
    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Audit Trail</p>
          <h2>操作审计日志</h2>
        </div>
        <button class="ghost-button" :disabled="loading" @click="loadLogs">刷新</button>
      </div>
      <div class="toolbar">
        <label class="audit-filter">
          <span class="audit-filter__label">动作</span>
          <select v-model="filters.action" class="audit-filter__control" aria-label="按动作筛选">
            <option value="">全部</option>
            <option v-for="item in actionOptions" :key="item" :value="item">{{ item }}</option>
          </select>
        </label>
        <label class="audit-filter">
          <span class="audit-filter__label">结果</span>
          <select v-model="filters.result" class="audit-filter__control" aria-label="按结果筛选">
            <option value="">全部</option>
            <option value="success">success</option>
            <option value="accepted">accepted</option>
          </select>
        </label>
        <label class="audit-filter">
          <span class="audit-filter__label">条数</span>
          <select v-model.number="filters.limit" class="audit-filter__control" aria-label="查看条数">
            <option :value="50">50</option>
            <option :value="100">100</option>
            <option :value="200">200</option>
          </select>
        </label>
        <button class="primary-button" @click="loadLogs">应用筛选</button>
      </div>
    </section>

    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Recent Events</p>
          <h2>最近操作</h2>
        </div>
      </div>
      <div class="table-like">
        <article v-for="item in logs" :key="item.id" class="task-card">
          <div class="task-card-head">
            <strong>{{ item.action }}</strong>
            <span>{{ formatTime(item.created_at) }}</span>
          </div>
          <div class="detail-chip-group">
            <span class="detail-chip">操作者 {{ item.actor_name || item.actor_id || '系统' }}</span>
            <span class="detail-chip">目标 {{ item.target_type }}#{{ item.target_id || '-' }}</span>
            <span class="detail-chip">结果 {{ item.result }}</span>
            <span class="detail-chip">IP {{ item.ip_address || '-' }}</span>
          </div>
          <pre class="mono-block">{{ formatDetail(item.detail) }}</pre>
        </article>
        <p v-if="!logs.length" class="panel-subcopy">暂无审计日志。</p>
      </div>
    </section>
  </section>
</template>

<style scoped>
.audit-filter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.audit-filter__label {
  color: var(--muted);
  font-size: 13px;
}

.audit-filter__control {
  min-height: 40px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
}
</style>
