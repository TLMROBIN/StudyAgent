<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { isAxiosError } from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createLLMModelConfig,
  createLLMProviderAccount,
  deleteLLMModelConfig,
  deleteLLMProviderAccount,
  fetchLLMModelConfigs,
  fetchLLMModelRouting,
  updateLLMModelRouting,
  probeLLMModel,
  type LLMModelRouting,
  type LLMModelProbe,
  type LLMProbeCheck,
  fetchLLMProviderAccounts,
  fetchLLMUsageSummary,
  type LLMModelConfig,
  type LLMModelConfigPayload,
  type LLMProviderAccount,
  type LLMProviderAccountPayload,
  type LLMUsageSummary,
  updateLLMModelConfig,
  updateLLMProviderAccount,
} from '../utils/api'

const accounts = ref<LLMProviderAccount[]>([])
const models = ref<LLMModelConfig[]>([])
const usage = ref<LLMUsageSummary[]>([])
const loading = ref(false)
const savingModel = ref(false)
const deletingAccountId = ref<number | null>(null)
const editingAccountId = ref<number | null>(null)
const editingModelId = ref<number | null>(null)
const accountOpen = ref(false)
const modelOpen = ref(false)
const savingAccount = ref(false)
const modelError = ref('')
const accountError = ref('')
const activeTab = ref('models')
const routing = ref<LLMModelRouting | null>(null)
const routingRestricted = ref(false)
const studentModelKeys = ref<string[]>([])
const topicPrimaryKey = ref<string | null>(null)
const savingRouting = ref(false)
const routingError = ref('')
const eligibleRoutingModels = computed(() => models.value.filter(model =>
  routing.value?.direct_text_keys.includes(model.model_key),
))
const probeResults = reactive<Record<number, LLMModelProbe>>({})
const probeErrors = reactive<Record<number, string>>({})
const probing = reactive<Record<number, boolean>>({})
const lastDefault = ref('')
const lastDefaultModelId = ref<number | null>(null)
let probeGeneration = 0
const errorIds: Record<string, string> = {
  model_key: 'model-key', provider_model: 'upstream-model', display_name: 'model-name',
  provider_account_id: 'model-provider', user_daily_request_limit: 'daily-requests',
  user_daily_token_limit: 'daily-tokens', max_completion_tokens: 'completion-tokens',
  provider_rolling_5h_request_limit: 'rolling-requests', provider_weekly_request_limit: 'weekly-requests',
}

const accountDefaults: LLMProviderAccountPayload = {
  provider_name: '', display_name: '', base_url: '', api_key: '',
  account_billing_type: 'pay_as_you_go', is_enabled: true,
}
const accountForm = reactive({ ...accountDefaults, api_key: '' })
const modelDefaults = {
  model_key: '', display_name: '', description: '', provider_account_id: 0, provider_model: '',
  billing_mode: 'request_count' as 'request_count' | 'token_usage' | 'free_local',
  user_daily_request_limit: 20 as number | undefined, user_daily_token_limit: 50000 as number | undefined,
  max_completion_tokens: 1024 as number | undefined, provider_rolling_5h_request_limit: undefined as number | undefined,
  provider_weekly_request_limit: undefined as number | undefined, count_cache_hit: false,
  capability_vision: false, vision_understanding_priority: false,
  is_primary: false, is_fallback: false, is_enabled: false,
}
const modelForm = reactive({ ...modelDefaults })

const canCreateModel = computed(() => accounts.value.some(account => account.id === modelForm.provider_account_id))
const modelSubmitText = computed(() => editingModelId.value ? '保存模型' : '创建模型')
const accountSubmitText = computed(() => editingAccountId.value ? '保存账户' : '创建账户')
const modelNames = computed(() => new Map(models.value.map(model => [model.model_key, model.display_name])))
const accountNames = computed(() => new Map(accounts.value.map(account => [account.id, account.display_name])))
const suggestedKey = computed(() => {
  const code = modelForm.provider_model.trim().split('/')
  if (/^v[0-9]+$/i.test(code[code.length - 1] ?? '')) code.pop()
  const base = (code[code.length - 1] ?? '').toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60)
  if (!base) return ''
  let key = base
  for (let suffix = 2; modelNames.value.has(key); suffix++) key = `${base}-${suffix}`
  return key
})

function modelName(key: string) {
  return modelNames.value.get(key) ?? (key === 'glm-5.3-flash-chat' ? 'GLM-5.3-Flash' : key)
}

function selectedModel() {
  return models.value.find(model => model.id === editingModelId.value)
}

function routeLabels(item: LLMModelConfig) {
  const active = routing.value
  if (!active) return ['用途待加载']
  const key = item.model_key
  const roles: string[] = []
  if (key === active.default_key) roles.push('默认答疑')
  const fallbackRank = active.fallback_keys.indexOf(key)
  if (fallbackRank >= 0) roles.push(`答疑备用 ${fallbackRank + 1}`)
  const visionRank = active.image_keys.indexOf(key)
  if (visionRank >= 0) roles.push(`拍照候选 ${visionRank + 1}`)
  if (active.image_first_keys.includes(key)) roles.push('选中时视觉优先')
  const topicRank = active.topic_keys.indexOf(key)
  if (topicRank >= 0) roles.push(topicRank === 0 ? '学科判断主模型' : '学科判断备用')
  return roles.length ? roles : ['用途未分配']
}

async function loadData() {
  probeGeneration++
  for (const id of Object.keys(probeResults)) delete probeResults[Number(id)]
  for (const id of Object.keys(probeErrors)) delete probeErrors[Number(id)]
  loading.value = true
  try {
    const [nextAccounts, nextModels, nextUsage, nextRouting] = await Promise.all([
      fetchLLMProviderAccounts(), fetchLLMModelConfigs(),
      fetchLLMUsageSummary().catch(() => []), fetchLLMModelRouting(),
    ])
    accounts.value = nextAccounts
    models.value = nextModels
    usage.value = nextUsage
    setRouting(nextRouting)
  } catch {
    ElMessage.error('模型管理数据加载失败，请刷新重试')
  } finally {
    loading.value = false
  }
}

function setRouting(next: LLMModelRouting) {
  routing.value = next
  routingRestricted.value = next.assignments?.student_keys != null
  studentModelKeys.value = (next.assignments?.student_keys ?? []).filter(key => key !== next.default_key)
  topicPrimaryKey.value = next.assignments?.topic_primary_key ?? null
}

async function saveRouting() {
  savingRouting.value = true
  routingError.value = ''
  try {
    setRouting(await updateLLMModelRouting({
      student_keys: routingRestricted.value && routing.value
        ? [routing.value.default_key, ...studentModelKeys.value] : null,
      topic_primary_key: topicPrimaryKey.value || null,
    }))
    ElMessage.success('模型用途已更新')
  } catch (error) {
    const detail = isAxiosError(error) ? error.response?.data?.detail : null
    routingError.value = typeof detail === 'string' ? detail : '无法保存模型用途，请刷新后重试'
  } finally {
    savingRouting.value = false
  }
}

function resetAccountForm() {
  editingAccountId.value = null
  accountError.value = ''
  Object.assign(accountForm, accountDefaults)
}

function addAccount() {
  resetAccountForm()
  accountOpen.value = true
}

function editAccount(item: LLMProviderAccount) {
  resetAccountForm()
  editingAccountId.value = item.id
  Object.assign(accountForm, {
    provider_name: item.provider_name, display_name: item.display_name, base_url: item.base_url,
    account_billing_type: item.account_billing_type, is_enabled: item.is_enabled,
  })
  accountOpen.value = true
}

function addModel() {
  editingModelId.value = null
  modelError.value = ''
  const previous = modelForm.provider_account_id
  Object.assign(modelForm, modelDefaults)
  modelForm.provider_account_id = accounts.value.find(account => account.id === previous)?.id
    ?? (accounts.value.length === 1 ? accounts.value[0].id : 0)
  modelOpen.value = true
}

function editModel(item: LLMModelConfig) {
  editingModelId.value = item.id
  modelError.value = ''
  Object.assign(modelForm, {
    model_key: item.model_key, display_name: item.display_name, description: item.description,
    provider_account_id: item.provider_account_id, provider_model: item.provider_model,
    capability_vision: item.capability_vision, vision_understanding_priority: item.vision_understanding_priority,
    is_enabled: item.is_enabled, is_primary: item.is_primary, is_fallback: item.is_fallback,
    billing_mode: item.quota_policy.billing_mode,
    user_daily_request_limit: item.quota_policy.user_daily_request_limit ?? undefined,
    user_daily_token_limit: item.quota_policy.user_daily_token_limit ?? undefined,
    max_completion_tokens: item.quota_policy.max_completion_tokens ?? undefined,
    provider_rolling_5h_request_limit: item.quota_policy.provider_rolling_5h_request_limit ?? undefined,
    provider_weekly_request_limit: item.quota_policy.provider_weekly_request_limit ?? undefined,
    count_cache_hit: item.quota_policy.count_cache_hit,
  })
  modelOpen.value = true
}

function restoreDefault() {
  const previous = models.value.find(model => model.model_key === lastDefault.value)
  const replacement = models.value.find(model => model.id === lastDefaultModelId.value)
  if (previous) {
    editModel(previous)
    modelForm.is_enabled = true
    modelForm.is_primary = true
  } else if (replacement) {
    editModel(replacement)
    modelForm.is_enabled = false
    modelForm.is_primary = false
    modelForm.is_fallback = false
  }
}

function buildModelPayload(): LLMModelConfigPayload {
  const original = selectedModel()
  return {
    model_key: modelForm.model_key.trim() || suggestedKey.value,
    display_name: modelForm.display_name.trim(),
    description: modelForm.description,
    provider_account_id: modelForm.provider_account_id,
    provider_model: modelForm.provider_model.trim(),
    capability_text: original?.capability_text ?? true,
    capability_vision: modelForm.capability_vision,
    vision_understanding_priority: modelForm.capability_vision && modelForm.vision_understanding_priority,
    is_enabled: modelForm.is_enabled,
    is_primary: modelForm.is_primary,
    is_fallback: modelForm.is_fallback,
    sort_order: original && original.is_primary === modelForm.is_primary ? original.sort_order : modelForm.is_primary ? 10 : 100,
    quota_policy: {
      billing_mode: modelForm.billing_mode,
      user_daily_request_limit: modelForm.billing_mode === 'request_count' ? modelForm.user_daily_request_limit : null,
      user_daily_token_limit: modelForm.billing_mode === 'token_usage' ? modelForm.user_daily_token_limit : null,
      max_completion_tokens: modelForm.billing_mode === 'token_usage' ? modelForm.max_completion_tokens : null,
      provider_rolling_5h_request_limit: modelForm.billing_mode === 'request_count' ? modelForm.provider_rolling_5h_request_limit : null,
      provider_weekly_request_limit: modelForm.billing_mode === 'request_count' ? modelForm.provider_weekly_request_limit : null,
      count_cache_hit: modelForm.count_cache_hit,
      school_daily_request_limit: original?.quota_policy.school_daily_request_limit,
      school_daily_token_limit: original?.quota_policy.school_daily_token_limit,
      fail_closed_on_store_error: original?.quota_policy.fail_closed_on_store_error ?? true,
    },
  }
}

async function submitAccount() {
  if (savingAccount.value) return
  accountError.value = ''
  const payload = {
    ...accountForm, display_name: accountForm.display_name.trim(),
    provider_name: accountForm.provider_name.trim(), base_url: accountForm.base_url.trim(),
    api_key: accountForm.api_key.trim() || undefined,
  }
  if (!payload.display_name || !payload.provider_name || !payload.base_url) {
    accountError.value = '请填写显示名称、供应商标识和 Base URL'
    return
  }
  if (!editingAccountId.value && !payload.api_key) {
    accountError.value = '请填写 API Key'
    return
  }
  savingAccount.value = true
  try {
    if (editingAccountId.value) {
      await updateLLMProviderAccount(editingAccountId.value, payload)
      ElMessage.success('供应商账户已更新')
    } else {
      const createdAccount = await createLLMProviderAccount({ ...payload, api_key: payload.api_key ?? '' })
      modelForm.provider_account_id = createdAccount.id
      ElMessage.success('供应商账户已创建')
    }
    accountOpen.value = false
    resetAccountForm()
    await loadData()
  } catch {
    accountError.value = '供应商账户保存失败，请检查字段后重试'
  } finally {
    savingAccount.value = false
  }
}

async function showModelError(message: string, field?: string) {
  modelError.value = message
  await nextTick()
  if (field) document.getElementById(errorIds[field])?.focus()
}

function nextDefaultKey(payload: LLMModelConfigPayload) {
  const ordered = models.value.filter(model => model.is_enabled && model.capability_text && model.id !== editingModelId.value)
    .map(model => ({
      id: model.id, model_key: model.model_key, sort_order: model.sort_order,
      is_primary: payload.is_primary ? false : model.is_primary,
    }))
  if (payload.is_enabled && payload.capability_text) {
    ordered.push({
      id: editingModelId.value ?? Number.MAX_SAFE_INTEGER,
      model_key: payload.model_key, sort_order: payload.sort_order ?? 100, is_primary: !!payload.is_primary,
    })
  }
  ordered.sort((a, b) => Number(b.is_primary) - Number(a.is_primary) || a.sort_order - b.sort_order || a.id - b.id)
  return ordered[0]?.model_key ?? 'glm-5.3-flash-chat'
}

async function submitModel() {
  if (savingModel.value) return
  modelError.value = ''
  const payload = buildModelPayload()
  if (!canCreateModel.value) return showModelError('请选择供应商账户', 'provider_account_id')
  if (!payload.provider_model) return showModelError('请填写供应商的上游模型名', 'provider_model')
  if (!/^[a-z0-9_-]{1,64}$/.test(payload.model_key)) {
    return showModelError('模型 Key 需填写 1–64 位小写字母、数字、下划线或连字符', 'model_key')
  }
  if (!payload.display_name) return showModelError('请填写显示名称', 'display_name')
  const quotas = payload.quota_policy
  if (quotas.billing_mode === 'request_count' && !quotas.user_daily_request_limit) {
    return showModelError('请填写每人每天的请求次数', 'user_daily_request_limit')
  }
  if (quotas.billing_mode === 'token_usage' && !quotas.user_daily_token_limit) {
    return showModelError('请填写每人每天的 Token 上限', 'user_daily_token_limit')
  }
  if (quotas.billing_mode === 'token_usage' && !quotas.max_completion_tokens) {
    return showModelError('请填写单次输出的 Token 上限', 'max_completion_tokens')
  }
  savingModel.value = true
  try {
    const before = routing.value?.default_key
    const after = nextDefaultKey(payload)
    const changesDefault = before && before !== after
    const original = selectedModel()
    const changesDefaultProvider = original && original.model_key === before && payload.model_key === after
      && (original.provider_account_id !== payload.provider_account_id || original.provider_model !== payload.provider_model)
    const replacesBuiltin = routing.value?.builtin_default && payload.is_enabled && payload.model_key === after
    if (changesDefault || changesDefaultProvider || replacesBuiltin) {
      const currentName = before ? modelName(before) : '内置答疑'
      const nextName = after === payload.model_key ? payload.display_name : modelName(after)
      const routeChange = changesDefaultProvider
        ? `${accountNames.value.get(original.provider_account_id)} / ${original.provider_model} → ${accountNames.value.get(payload.provider_account_id)} / ${payload.provider_model}`
        : `${currentName} → ${nextName}`
      try {
        await ElMessageBox.confirm(
          `${routeChange}。此设置用于未选择模型的答疑。`,
          '更改默认答疑模型',
          { confirmButtonText: '确认更改', cancelButtonText: '返回编辑', type: 'warning' },
        )
      } catch {
        return
      }
    }
    const modelId = editingModelId.value
    const saved = modelId ? await updateLLMModelConfig(modelId, payload) : await createLLMModelConfig(payload)
    if (changesDefault) {
      lastDefault.value = before
      lastDefaultModelId.value = saved.id
    }
    modelOpen.value = false
    ElMessage.success(modelId ? '模型配置已更新' : '模型配置已创建')
    await loadData()
  } catch (error) {
    const response = isAxiosError(error) ? error.response : undefined
    if (response?.status === 409 && typeof response.data?.detail === 'string') {
      return response.data.detail === 'Model key already exists'
        ? showModelError('模型 Key 已存在，请更换后重试', 'model_key')
        : showModelError(response.data.detail)
    }
    if (response?.status === 404) return showModelError('供应商账户或模型配置已不存在，请刷新后重试', 'provider_account_id')
    if (response?.status === 422) {
      const location = Array.isArray(response.data?.detail) ? response.data.detail[0]?.loc : undefined
      return showModelError('模型配置校验失败，请检查对应字段与取值范围', Array.isArray(location) ? location[location.length - 1] : undefined)
    }
    return showModelError('模型配置保存失败，请稍后重试')
  } finally {
    savingModel.value = false
  }
}

async function testModel(item: LLMModelConfig) {
  if (probing[item.id]) return
  probing[item.id] = true
  delete probeResults[item.id]
  delete probeErrors[item.id]
  const generation = probeGeneration
  try {
    const result = await probeLLMModel(item.id)
    if (generation === probeGeneration) probeResults[item.id] = result
  } catch (error) {
    const detail = isAxiosError(error) ? error.response?.data?.detail : undefined
    if (generation === probeGeneration) {
      probeErrors[item.id] = typeof detail === 'string' ? detail : '无法完成连接测试，请稍后重试'
    }
  } finally {
    delete probing[item.id]
  }
}

function checkLabel(name: string, check?: LLMProbeCheck) {
  if (check?.status === 'passed') return `${name}已验证 · ${check.elapsed_ms} ms`
  if (check?.status === 'failed') return `${name}失败 · ${check.elapsed_ms} ms`
  return `${name}未验证`
}

async function deleteAccount(item: LLMProviderAccount) {
  if (deletingAccountId.value !== null) return
  deletingAccountId.value = item.id
  try {
    try {
      await ElMessageBox.confirm(`确认删除供应商账户 ${item.display_name}？系统会检查模型配置和历史引用。`, '删除供应商账户', {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      })
    } catch {
      return
    }
    try {
      await deleteLLMProviderAccount(item.id)
    } catch (error) {
      const response = isAxiosError(error) ? error.response : undefined
      const detail = response?.data?.detail
      ElMessage.error(response?.status === 409 && typeof detail === 'string' ? detail
        : response?.status === 404 ? '供应商账户已不存在，请刷新列表' : '供应商账户删除失败，请稍后重试')
      return
    }
    if (editingAccountId.value === item.id) resetAccountForm()
    ElMessage.success('供应商账户已删除')
    await loadData()
  } finally {
    deletingAccountId.value = null
  }
}

async function deleteModel(item: LLMModelConfig) {
  try {
    await ElMessageBox.confirm(`确认删除模型 ${item.display_name}（${item.model_key}）？`, '删除模型配置', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }

  try {
    await deleteLLMModelConfig(item.id)
  } catch (error) {
    const detail = isAxiosError(error) ? error.response?.data?.detail : null
    ElMessage.error(typeof detail === 'string' ? detail : '无法删除模型，请刷新后重试')
    return
  }
  delete probeResults[item.id]
  delete probeErrors[item.id]
  if (editingModelId.value === item.id) {
    modelOpen.value = false
  }
  ElMessage.success('模型配置已删除')
  await loadData()
}

onMounted(() => {
  void loadData()
})
</script>

<template>
  <section class="panel model-workspace" aria-labelledby="model-page-title">
    <header class="model-toolbar">
      <h2 id="model-page-title">模型管理</h2>
      <div class="table-action-group">
        <button class="ghost-button" type="button" :disabled="loading" @click="loadData">刷新</button>
        <button v-if="activeTab === 'accounts'" class="primary-button" type="button" @click="addAccount">添加供应商</button>
        <button v-else class="primary-button" type="button" @click="addModel">添加模型</button>
      </div>
    </header>

    <div v-if="routing" class="routing-summary" aria-label="当前模型路由">
      <span><b>默认答疑</b> {{ modelName(routing.default_key) }}<template v-if="routing.builtin_default">（内置入口）</template><template v-else-if="!routing.direct_text_keys.includes(routing.default_key)">（直连配置不可用）</template></span>
      <span v-if="routing.default_uses_generic"><b>通用答疑</b> {{ routing.generic_models.join(' → ') || '未分配' }}</span>
      <span v-else><b>答疑备用</b> {{ routing.fallback_keys.filter(key => key !== routing?.default_key).map(modelName).join(' → ') || '未分配' }}</span>
      <span><b>学科判断</b> {{ routing.topic_keys.map(modelName).join(' → ') || '未分配' }}</span>
      <span><b>拍照候选</b> {{ routing.image_keys.slice(0, 2).map(modelName).join(' → ') || '未分配' }}<template v-if="routing.image_keys.length > 2"> · 共 {{ routing.image_keys.length }} 个</template></span>
      <button v-if="lastDefault && lastDefault !== routing.default_key && (modelNames.has(lastDefault) || models.some(model => model.id === lastDefaultModelId))" class="ghost-button restore-button" type="button" @click="restoreDefault">恢复默认为 {{ modelName(lastDefault) }}</button>
    </div>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="模型" name="models">
        <p id="probe-scope" class="model-note">测试只调用该模型，使用合成文本和图片，可能产生供应商用量。</p>
        <ul v-if="models.length" class="model-list" aria-label="已配置模型">
          <li v-for="item in models" :key="item.id" class="model-row">
            <div class="model-identity">
              <strong>{{ item.display_name }}</strong>
              <span class="model-meta">{{ accountNames.get(item.provider_account_id) || '供应商账户缺失' }} · <code>{{ item.model_key }}</code></span>
              <code class="model-upstream" :title="item.provider_model">{{ item.provider_model }}</code>
            </div>
            <div class="model-assignment">
              <div class="detail-chip-group">
                <span class="detail-chip" :class="{ 'detail-chip--success': item.is_enabled }">{{ item.is_enabled ? '已启用' : '已停用' }}</span>
                <span class="detail-chip">{{ !routing ? '可选状态待加载' : routing.student_keys.includes(item.model_key) ? '学生端可选' : '学生端不可选' }}</span>
              </div>
              <div class="model-roles">{{ routeLabels(item).join(' · ') }}</div>
              <small v-if="routing?.student_keys.includes(item.model_key) && !routing.direct_text_keys.includes(item.model_key)">直连配置不可用，按路由回退</small>
            </div>
            <div class="model-controls">
              <div class="table-action-group">
                <button class="ghost-button" type="button" aria-describedby="probe-scope" :aria-label="`测试连接 ${item.display_name}`" :disabled="probing[item.id]" @click="testModel(item)">{{ probing[item.id] ? '测试中…' : '测试连接' }}</button>
                <button class="ghost-button" type="button" :aria-label="`编辑 ${item.display_name}`" @click="editModel(item)">编辑</button>
              </div>
              <div class="probe-results" role="status" aria-live="polite">
                <template v-if="!probing[item.id]">
                  <span>{{ checkLabel('文本流式', probeResults[item.id]?.text) }}</span>
                  <span>{{ checkLabel('图片', probeResults[item.id]?.vision) }}</span>
                  <span v-if="probeErrors[item.id]" class="danger-text">{{ probeErrors[item.id] }}</span>
                  <span v-if="probeResults[item.id]?.text.detail && probeResults[item.id]?.text.status === 'failed'" class="danger-text">{{ probeResults[item.id].text.detail }}</span>
                  <span v-if="probeResults[item.id]?.vision.detail && probeResults[item.id]?.vision.status === 'failed'" class="danger-text">{{ probeResults[item.id].vision.detail }}</span>
                </template>
                <span v-else>正在测试已保存的配置</span>
              </div>
            </div>
          </li>
        </ul>
        <p v-else-if="!loading" class="model-note">暂无模型配置。先在供应商页保存账户，再添加模型。</p>
        <form v-if="routing" class="route-notes route-settings" @submit.prevent="saveRouting">
          <h3>模型用途</h3>
          <label>
            <input v-model="routingRestricted" type="checkbox" :disabled="savingRouting" />
            限定学生可选模型
          </label>
          <p>默认答疑 {{ modelName(routing.default_key) }} 始终显示。勾选后，可额外开放以下模型。</p>
          <el-select v-if="routingRestricted" v-model="studentModelKeys" multiple aria-label="学生可选模型" :disabled="savingRouting">
            <el-option v-for="model in eligibleRoutingModels.filter(item => item.model_key !== routing?.default_key)"
              :key="model.model_key" :label="model.display_name" :value="model.model_key" />
          </el-select>
          <label for="topic-primary">学科判断主模型</label>
          <el-select id="topic-primary" v-model="topicPrimaryKey" clearable placeholder="沿用环境配置" :disabled="savingRouting">
            <el-option v-for="model in eligibleRoutingModels" :key="model.model_key" :label="model.display_name" :value="model.model_key" />
          </el-select>
          <p>仅在规则和本地模型未判定时使用。备用沿用环境配置。</p>
          <button type="submit" class="primary-button" :disabled="loading || savingRouting">保存模型用途</button>
          <p v-if="routingError" role="alert" class="danger-text">{{ routingError }}</p>
        </form>
        <details v-if="routing" class="route-notes">
          <summary>路由条件</summary>
          <p>未指定模型时使用默认答疑，学生原有选择可优先。答疑备用仅在已选模型有可用直连路由且未输出时尝试，已选备用不会再次调用自己。</p>
          <p>拍照优先尝试选中的可用视觉模型，其余候选按顺序补位。支持视觉优先的模型可在选中后优先尝试视觉；图片处理也可能使用本地 OCR。</p>
        </details>
      </el-tab-pane>

      <el-tab-pane label="供应商" name="accounts" lazy>
        <ul v-if="accounts.length" class="model-list" aria-label="供应商账户">
          <li v-for="item in accounts" :key="item.id" class="model-row account-row">
            <div class="model-identity"><strong>{{ item.display_name }}</strong><code class="model-upstream">{{ item.base_url }}</code></div>
            <div class="model-assignment">
              <span>{{ item.provider_name }} · {{ item.is_enabled ? '已启用' : '已停用' }}</span>
              <span class="model-meta">{{ item.has_api_key ? 'API Key 已配置' : 'API Key 待配置' }}</span>
            </div>
            <div class="table-action-group">
              <button class="ghost-button" type="button" :aria-label="`编辑供应商 ${item.display_name}`" @click="editAccount(item)">编辑</button>
              <button class="ghost-button danger-text" type="button" :aria-label="`删除供应商 ${item.display_name}`" :disabled="deletingAccountId !== null" @click="deleteAccount(item)">删除</button>
            </div>
          </li>
        </ul>
        <p v-else-if="!loading" class="model-note">暂无供应商账户。</p>
      </el-tab-pane>

      <el-tab-pane label="今日用量" name="usage" lazy>
        <el-table :data="usage" stripe>
          <el-table-column prop="model_key" label="模型" min-width="140" />
          <el-table-column prop="billing_mode" label="计费模式" width="120" />
          <el-table-column prop="request_count" label="请求数" width="120" />
          <el-table-column prop="total_tokens" label="Tokens" width="120" />
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="accountOpen" :title="editingAccountId ? '编辑供应商账户' : '添加供应商'" width="min(560px, 94vw)" :close-on-click-modal="false" :close-on-press-escape="!savingAccount" :show-close="!savingAccount">
      <form class="model-editor" @submit.prevent="submitAccount">
        <div class="model-editor-fields">
          <label for="account-name">显示名称</label><el-input id="account-name" v-model="accountForm.display_name" maxlength="64" />
          <label for="account-provider">供应商标识</label><el-input id="account-provider" v-model="accountForm.provider_name" maxlength="64" />
          <label for="account-url">Base URL</label><el-input id="account-url" v-model="accountForm.base_url" maxlength="255" />
          <label for="account-key">API Key</label><el-input id="account-key" v-model="accountForm.api_key" type="password" show-password :placeholder="editingAccountId ? '留空保留现有 Key' : ''" />
          <label for="account-billing">账户计费类型</label>
          <el-select id="account-billing" v-model="accountForm.account_billing_type">
            <el-option label="Token Plan" value="token_plan" /><el-option label="按量付费" value="pay_as_you_go" /><el-option label="本地模型" value="local" />
          </el-select>
          <label for="account-enabled">启用账户</label><input id="account-enabled" v-model="accountForm.is_enabled" type="checkbox" class="model-toggle" />
        </div>
        <p v-if="accountError" class="form-error" role="alert">{{ accountError }}</p>
        <div class="editor-actions">
          <button class="ghost-button" type="button" :disabled="savingAccount" @click="accountOpen = false">取消</button>
          <button class="primary-button" type="submit" :disabled="savingAccount">{{ accountSubmitText }}</button>
        </div>
      </form>
    </el-dialog>

    <el-dialog v-model="modelOpen" :title="editingModelId ? '编辑模型' : '添加模型'" width="min(640px, 94vw)" :close-on-click-modal="false" :close-on-press-escape="!savingModel" :show-close="!savingModel">
      <form class="model-editor" @submit.prevent="submitModel">
        <div class="model-editor-fields">
          <label for="model-provider">供应商账户</label>
          <el-select id="model-provider" v-model="modelForm.provider_account_id" placeholder="选择供应商">
            <el-option v-for="account in accounts" :key="account.id" :label="account.display_name" :value="account.id" />
          </el-select>
          <label for="upstream-model">上游模型名</label><el-input id="upstream-model" v-model="modelForm.provider_model" maxlength="128" placeholder="供应商 Model Code，例如 qwen/qwen4-max/v1" />
          <label for="model-key">内部模型 Key</label><el-input id="model-key" v-model="modelForm.model_key" maxlength="64" :readonly="!!editingModelId" :placeholder="suggestedKey ? `留空采用 ${suggestedKey}` : '例如 qwen4-max'" />
          <label for="model-name">显示名称</label><el-input id="model-name" v-model="modelForm.display_name" maxlength="80" />
          <label for="model-description">描述</label><el-input id="model-description" v-model="modelForm.description" maxlength="255" />
          <label for="model-billing">计费模式</label>
          <el-select id="model-billing" v-model="modelForm.billing_mode">
            <el-option label="按请求次数" value="request_count" /><el-option label="按 Token" value="token_usage" /><el-option label="本地免费" value="free_local" />
          </el-select>
          <template v-if="modelForm.billing_mode === 'request_count'">
            <label for="daily-requests">每人每日（次）</label><el-input-number id="daily-requests" v-model="modelForm.user_daily_request_limit" :min="1" controls-position="right" />
            <label for="rolling-requests">供应商每 5 小时（次）</label><el-input-number id="rolling-requests" v-model="modelForm.provider_rolling_5h_request_limit" :min="1" controls-position="right" placeholder="留空不限" />
            <label for="weekly-requests">供应商每周（次）</label><el-input-number id="weekly-requests" v-model="modelForm.provider_weekly_request_limit" :min="1" controls-position="right" placeholder="留空不限" />
          </template>
          <template v-if="modelForm.billing_mode === 'token_usage'">
            <label for="daily-tokens">每人每日（Token）</label><el-input-number id="daily-tokens" v-model="modelForm.user_daily_token_limit" :min="1" controls-position="right" />
            <label for="completion-tokens">单次输出（Token）</label><el-input-number id="completion-tokens" v-model="modelForm.max_completion_tokens" :min="1" controls-position="right" />
          </template>
          <label for="model-cache">缓存命中计入额度</label><input id="model-cache" v-model="modelForm.count_cache_hit" type="checkbox" class="model-toggle" />
          <label for="model-enabled">启用模型</label><input id="model-enabled" v-model="modelForm.is_enabled" type="checkbox" class="model-toggle" />
          <label for="model-primary">设为默认答疑</label><input id="model-primary" v-model="modelForm.is_primary" type="checkbox" class="model-toggle" :disabled="!modelForm.is_enabled && !modelForm.is_primary" />
          <label for="model-fallback">设为答疑备用</label><input id="model-fallback" v-model="modelForm.is_fallback" type="checkbox" class="model-toggle" :disabled="!modelForm.is_enabled && !modelForm.is_fallback" />
          <label for="model-vision">支持图片理解</label><input id="model-vision" v-model="modelForm.capability_vision" type="checkbox" class="model-toggle" />
          <label for="model-vision-first">选中时视觉优先</label><input id="model-vision-first" v-model="modelForm.vision_understanding_priority" type="checkbox" class="model-toggle" :disabled="!modelForm.capability_vision" />
        </div>
        <p v-if="modelError" class="form-error" role="alert">{{ modelError }}</p>
        <div class="editor-actions">
          <button v-if="selectedModel()" class="ghost-button danger-text" type="button" :disabled="savingModel" @click="deleteModel(selectedModel()!)">删除模型</button>
          <button class="ghost-button" type="button" :disabled="savingModel" @click="modelOpen = false">取消</button>
          <button class="primary-button" type="submit" :disabled="savingModel">{{ modelSubmitText }}</button>
        </div>
      </form>
    </el-dialog>
  </section>
</template>

<style scoped>
.model-workspace { padding: clamp(14px, 2vw, 22px); }
.model-toolbar, .model-row { display: grid; align-items: start; gap: 12px; }
.model-toolbar { grid-template-columns: 1fr auto; align-items: center; margin-bottom: 12px; }
.model-toolbar h2 { margin: 0; font-size: 24px; }
.routing-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 18px; padding: 9px 12px; background: #e9f2ee; border-radius: 8px; color: #233d35; font-size: 13px; }
.routing-summary b { margin-right: 4px; }
.restore-button { min-height: 36px; }
.model-note { margin: 0 0 8px; color: var(--muted, #526178); font-size: 13px; }
.model-list { margin: 0; padding: 0; list-style: none; }
.model-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1.05fr) minmax(180px, 1fr); padding: 12px 0; border-top: 1px solid var(--line, #dce5df); }
.model-identity, .model-assignment, .model-controls { display: grid; align-content: start; min-width: 0; gap: 5px; }
.model-identity strong { font-size: 16px; }
.model-meta, .model-upstream, .probe-results, .model-assignment small { color: var(--muted, #526178); font-size: 12px; overflow-wrap: anywhere; }
.model-roles { color: #195747; font-size: 13px; }
.probe-results { display: flex; flex-wrap: wrap; gap: 2px 8px; }
.danger-text { color: #b91c1c; }
.probe-results .danger-text { flex-basis: 100%; }
.model-toolbar button, .model-row button, .editor-actions button { min-height: 44px; }
.model-controls button, .account-row button { padding: 5px 9px; }
.route-notes { margin-top: 8px; font-size: 13px; color: var(--muted, #526178); }
.route-notes summary { min-height: 44px; display: list-item; padding: 10px 0; cursor: pointer; }
.route-notes p { margin: 4px 0 8px; }
.model-editor { display: flex; flex-direction: column; max-height: 62vh; gap: 8px; }
.model-editor-fields { display: grid; grid-template-columns: minmax(115px, auto) minmax(0, 1fr); align-items: center; gap: 9px 12px; min-height: 0; overflow: auto; padding: 2px 4px; }
.model-editor .el-select { width: 100%; }
.model-toggle { width: 18px; height: 18px; accent-color: #0f766e; }
.form-error { margin: 0; color: #b91c1c; }
.editor-actions { display: flex; flex-wrap: wrap; gap: 8px; justify-content: flex-end; border-top: 1px solid var(--line, #dce5df); padding: 8px 0 0; }
@media (max-width: 620px) {
  .model-row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .model-controls { grid-column: 1 / -1; }
  .model-editor-fields { grid-template-columns: 1fr; }
}
.route-settings {
  display: grid;
  gap: 0.6rem;
  justify-items: start;
}
.route-settings h3, .route-settings p { margin: 0; }
.route-settings .el-select { width: min(100%, 28rem); }
</style>
