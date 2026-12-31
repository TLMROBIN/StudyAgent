<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { toastError, toastSuccess } from '../utils/notify'

import { api } from '../utils/api'

interface AgentConfigItem {
  id: number
  version: number
  system_prompt: string
  guidance_params: Record<string, unknown>
  subject_prompts: Record<string, string>
  filter_rules?: Record<string, unknown>
  is_active: boolean
}

const SUBJECTS = ['语文', '数学', '英语', '物理', '化学', '生物', '政治', '历史', '地理']

const configs = ref<AgentConfigItem[]>([])
const form = reactive({
  system_prompt: '',
  max_questions_per_turn: 2,
  fallback_after_turns: 3,
  incentive_enabled: false,
  incentive_daily_cap: 60,
  incentive_followup_points: 2,
  incentive_early_resolved_points: 15,
  incentive_fallback_resolved_points: 5,
  incentive_practice_points: 8,
  incentive_reflection_points: 5,
})
// 每科追加提示词与可选 max_questions 覆盖（留空=继承全局）
const subjectPrompts = reactive<Record<string, string>>(
  Object.fromEntries(SUBJECTS.map((s) => [s, ''])),
)
const subjectMaxQuestions = reactive<Record<string, number | null>>(
  Object.fromEntries(SUBJECTS.map((s) => [s, null])),
)
// 每科可选 temperature 覆盖（留空=继承默认 0.3；数学/物理推荐 0.15，写作类推荐 0.5-0.6）
const subjectTemperature = reactive<Record<string, number | null>>(
  Object.fromEntries(SUBJECTS.map((s) => [s, null])),
)
const agentConfigCollectionPath = '/agent-config/'
// 九科推荐模板（后端只读端点提供），null = 尚未加载
const subjectPromptDefaults = ref<Record<string, string> | null>(null)

async function loadConfigs() {
  const { data } = await api.get<AgentConfigItem[]>(agentConfigCollectionPath)
  configs.value = data
  const active = data.find((item) => item.is_active)
  if (active) {
    const incentive = (active.guidance_params?.incentive || {}) as Record<string, unknown>
    const points = (incentive.points || {}) as Record<string, unknown>
    const bySubject = (active.guidance_params?.by_subject || {}) as Record<string, Record<string, unknown>>
    form.system_prompt = active.system_prompt
    form.max_questions_per_turn = Number(active.guidance_params?.max_questions_per_turn || 2)
    form.fallback_after_turns = Number(active.guidance_params?.fallback_after_turns || 3)
    form.incentive_enabled = incentive.enabled === true
    form.incentive_daily_cap = Number(incentive.daily_total_cap ?? 60)
    form.incentive_followup_points = Number(points.followup_answered ?? 2)
    form.incentive_early_resolved_points = Number(points.early_resolved ?? 15)
    form.incentive_fallback_resolved_points = Number(points.resolved_after_fallback ?? 5)
    form.incentive_practice_points = Number(points.practice_passed ?? 8)
    form.incentive_reflection_points = Number(points.reflection_submitted ?? 5)
    for (const subject of SUBJECTS) {
      subjectPrompts[subject] = active.subject_prompts?.[subject] || ''
      const override = bySubject[subject] || {}
      const llmParams = (override.llm_params || {}) as Record<string, unknown>
      subjectMaxQuestions[subject] = typeof override.max_questions_per_turn === 'number'
        ? override.max_questions_per_turn
        : null
      subjectTemperature[subject] = typeof llmParams.temperature === 'number' ? llmParams.temperature : null
    }
  }
}

async function ensureDefaultsLoaded(): Promise<Record<string, string>> {
  if (subjectPromptDefaults.value === null) {
    const { data } = await api.get<Record<string, string>>('/agent-config/subject-prompt-defaults')
    subjectPromptDefaults.value = data ?? {}
  }
  return subjectPromptDefaults.value
}

async function fillSubjectDefault(subject: string) {
  const defaults = await ensureDefaultsLoaded()
  const template = (defaults[subject] ?? '').trim()
  if (!template) {
    toast(`暂无 ${subject} 的推荐模板`, 'warning')
    return
  }
  if ((subjectPrompts[subject] ?? '').trim()) {
    toast(`${subject} 已有内容，请先清空后再填充`, 'warning')
    return
  }
  subjectPrompts[subject] = template
  toastSuccess(`已填充 ${subject} 推荐模板`)
}

async function fillAllSubjectDefaults() {
  const defaults = await ensureDefaultsLoaded()
  let filled = 0
  for (const subject of SUBJECTS) {
    const template = (defaults[subject] ?? '').trim()
    if (template && !(subjectPrompts[subject] ?? '').trim()) {
      subjectPrompts[subject] = template
      filled += 1
    }
  }
  toastSuccess(filled > 0 ? `已为 ${filled} 个学科填充推荐模板（已有内容的学科未覆盖）` : '所有学科均已有内容，未做填充')
}

async function createConfig() {
  const active = configs.value.find((item) => item.is_active)
  const guidanceParams: Record<string, unknown> = structuredClone(active?.guidance_params || {})
  Object.assign(guidanceParams, {
    max_questions_per_turn: form.max_questions_per_turn,
    fallback_after_turns: form.fallback_after_turns,
  })
  const previousIncentive = (guidanceParams.incentive || {}) as Record<string, unknown>
  const previousPoints = (previousIncentive.points || {}) as Record<string, unknown>
  guidanceParams.incentive = {
    ...previousIncentive,
    enabled: form.incentive_enabled,
    daily_total_cap: form.incentive_daily_cap,
    points: {
      ...previousPoints,
      followup_answered: form.incentive_followup_points,
      early_resolved: form.incentive_early_resolved_points,
      resolved_after_fallback: form.incentive_fallback_resolved_points,
      practice_passed: form.incentive_practice_points,
      reflection_submitted: form.incentive_reflection_points,
    },
  }
  const bySubject = structuredClone(
    (guidanceParams.by_subject || {}) as Record<string, Record<string, unknown>>,
  )
  for (const subject of SUBJECTS) {
    const override: Record<string, unknown> = { ...(bySubject[subject] || {}) }
    const value = subjectMaxQuestions[subject]
    if (typeof value === 'number' && value >= 1 && value <= 3) {
      override.max_questions_per_turn = value
    } else {
      delete override.max_questions_per_turn
    }
    const llmParams = { ...((override.llm_params || {}) as Record<string, unknown>) }
    const temperature = subjectTemperature[subject]
    if (typeof temperature === 'number' && temperature >= 0 && temperature <= 1.5) {
      llmParams.temperature = temperature
    } else {
      delete llmParams.temperature
    }
    if (Object.keys(llmParams).length > 0) {
      override.llm_params = llmParams
    } else {
      delete override.llm_params
    }
    if (Object.keys(override).length > 0) {
      bySubject[subject] = override
    } else {
      delete bySubject[subject]
    }
  }
  if (Object.keys(bySubject).length > 0) {
    guidanceParams.by_subject = bySubject
  } else {
    delete guidanceParams.by_subject
  }
  const promptsPayload: Record<string, string> = { ...(active?.subject_prompts || {}) }
  for (const subject of SUBJECTS) {
    const text = (subjectPrompts[subject] ?? '').trim()
    if (text) {
      promptsPayload[subject] = text
    }
  }
  await api.post(agentConfigCollectionPath, {
    system_prompt: form.system_prompt,
    guidance_params: guidanceParams,
    subject_prompts: promptsPayload,
    filter_rules: active?.filter_rules || {},
  })
  toastSuccess('已创建新版本')
  await loadConfigs()
}

async function activateConfig(id: number) {
  await api.post(`/agent-config/${id}/activate`)
  toastSuccess('已切换生效版本')
  await loadConfigs()
}

onMounted(async () => {
  await loadConfigs()
})
</script>

<template>
  <section class="dashboard-stack">
    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Prompt Versioning</p>
          <h2>智能体配置</h2>
        </div>
      </div>
      <textarea
        v-model="form.system_prompt"
        class="agent-textarea"
        rows="8"
        placeholder="输入新版系统提示词（全局）"
        aria-label="新版系统提示词"
      ></textarea>
      <div class="param-row">
        <label>
          每轮最多引导问题数
          <input v-model.number="form.max_questions_per_turn" class="agent-number" type="number" min="1" max="3" />
        </label>
        <label>
          兜底分步阶段轮次
          <input v-model.number="form.fallback_after_turns" class="agent-number" type="number" min="1" max="6" />
        </label>
      </div>
      <section class="incentive-config">
        <div class="panel-header panel-header--wrap">
          <div>
            <p class="eyebrow">Student Incentive</p>
            <h3>学生成长激励</h3>
            <p class="panel-subcopy">默认关闭。完成部署与回归验证后，再通过新配置版本显式开启。</p>
          </div>
                    <label class="checkbox-label-inline" for="incentive-enabled-toggle">
            <input id="incentive-enabled-toggle" v-model="form.incentive_enabled" type="checkbox" />
            {{ form.incentive_enabled ? '启用' : '关闭' }}
          </label>
        </div>
        <div class="param-row">
          <label>每日总积分上限<input v-model.number="form.incentive_daily_cap" class="agent-number" type="number" min="0" max="500" /></label>
          <label>跟随引导<input v-model.number="form.incentive_followup_points" class="agent-number" type="number" min="0" max="50" /></label>
          <label>兜底前解决<input v-model.number="form.incentive_early_resolved_points" class="agent-number" type="number" min="0" max="100" /></label>
          <label>兜底后解决<input v-model.number="form.incentive_fallback_resolved_points" class="agent-number" type="number" min="0" max="100" /></label>
          <label>练习通过<input v-model.number="form.incentive_practice_points" class="agent-number" type="number" min="0" max="100" /></label>
          <label>提交反思<input v-model.number="form.incentive_reflection_points" class="agent-number" type="number" min="0" max="100" /></label>
        </div>
      </section>
      <div class="subject-collapse">
        <details
          v-for="subject in SUBJECTS"
          :key="subject"
          class="subject-collapse__item"
        >
          <summary>{{ subject }} 专项配置</summary>
          <textarea
            v-model="subjectPrompts[subject]"
            class="agent-textarea"
            rows="4"
            :placeholder="`${subject} 追加提示词（可选，留空则不追加）`"
            :aria-label="`${subject} 追加提示词`"
          ></textarea>
          <button class="ghost-button fill-default-button" @click="fillSubjectDefault(subject)">
            填充推荐模板
          </button>
          <label class="subject-param">
            该科每轮引导问题数（留空继承全局）
            <input
              v-model.number="subjectMaxQuestions[subject]"
              class="agent-number"
              type="number"
              min="1"
              max="3"
              :aria-label="`${subject} 每轮引导问题数`"
            />
          </label>
          <label class="subject-param">
            该科 LLM temperature（留空继承默认 0.3；理科推荐 0.15，写作类推荐 0.5-0.6）
            <input
              v-model.number="subjectTemperature[subject]"
              class="agent-number"
              type="number"
              min="0"
              max="1.5"
              step="0.05"
              :aria-label="`${subject} LLM temperature`"
            />
          </label>
        </details>
      </div>
      <div class="action-row">
        <button class="ghost-button" @click="fillAllSubjectDefaults">一键填充全部推荐模板</button>
        <button class="primary-button" @click="createConfig">创建新版本</button>
      </div>
    </section>
    <section class="panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Version List</p>
          <h2>配置版本</h2>
        </div>
      </div>
      <article v-for="item in configs" :key="item.id" class="version-card">
        <div>
          <strong>v{{ item.version }}</strong>
          <span>{{ item.is_active ? '当前生效' : '未启用' }}</span>
        </div>
        <p>{{ item.system_prompt }}</p>
        <p v-if="Object.keys(item.subject_prompts ?? {}).length" class="subject-tags">
          分学科提示词：{{ Object.keys(item.subject_prompts ?? {}).join('、') }}
        </p>
        <button class="ghost-button" :disabled="item.is_active" @click="activateConfig(item.id)">设为生效版本</button>
      </article>
    </section>
  </section>
</template>

<style scoped>
.agent-textarea {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fff;
  color: var(--ink);
  font: inherit;
  line-height: 1.55;
  resize: vertical;
  box-sizing: border-box;
}

.agent-textarea:focus {
  border-color: rgba(51, 65, 85, 0.62);
  outline: none;
  box-shadow: var(--focus-ring);
}

.agent-number {
  min-height: 36px;
  width: 110px;
  padding: 5px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
}

.subject-collapse {
  display: grid;
  gap: 8px;
}

.subject-collapse__item {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 12px;
  background: #fff;
}

.subject-collapse__item summary {
  cursor: pointer;
  font-weight: 600;
  min-height: 36px;
  display: flex;
  align-items: center;
}

.subject-collapse__item[open] summary {
  margin-bottom: 8px;
}

.param-row {
  display: flex;
  gap: 24px;
  margin: 12px 0;
  flex-wrap: wrap;
}
.param-row label,
.subject-param {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  color: var(--el-text-color-regular, #606266);
}
.incentive-config {
  display: grid;
  gap: 12px;
  margin: 18px 0;
  padding: 18px;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: rgba(53, 112, 99, .05);
}
.subject-collapse {
  margin: 12px 0;
}
.subject-param {
  margin-top: 10px;
}
.subject-tags {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
}
.fill-default-button {
  margin-top: 8px;
  font-size: 12px;
}
.action-row {
  display: flex;
  gap: 12px;
  align-items: center;
  margin-top: 12px;
}
</style>
