<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { isAxiosError } from 'axios'
import { confirmDialog, toastError, toastSuccess } from '../utils/notify'

import {
  createLLMModelConfig,
  createLLMProviderAccount,
  deleteLLMModelConfig,
  deleteLLMProviderAccount,
  fetchLLMModelConfigs,
  fetchLLMModelRouting,
  fetchLLMProviderAccounts,
  fetchLLMUsageSummary,
  probeLLMModel,
  type LLMModelConfig,
  type LLMModelConfigPayload,
  type LLMModelProbe,
  type LLMModelRouting,
  type LLMProviderAccount,
  type LLMProviderAccountPayload,
  type LLMUsageSummary,
  updateLLMModelConfig,
  updateLLMModelRouting,
  updateLLMProviderAccount,
} from '../utils/api'
import {
  describeDeleteBlockers,
  describeModelStages,
  describeProbeCheck,
  isAccountUsable,
  isLegacyModelKey,
  normalizeModelRouting,
  validateModelKeyInput,
  type DispositionTarget,
  type ModelDeleteBlockerReport,
  type ModelStageReport,
} from '../utils/modelRouting'

const accounts = ref<LLMProviderAccount[]>([])
const models = ref<LLMModelConfig[]>([])
const usage = ref<LLMUsageSummary[]>([])
const loading = ref(false)
const loadError = ref('')
const routingLoadError = ref('')
const savingModel = ref(false)
const deletingAccountId = ref<number | null>(null)
const deletingModelId = ref<number | null>(null)
const editingAccountId = ref<number | null>(null)
const editingModelId = ref<number | null>(null)
const accountOpen = ref(false)
const modelOpen = ref(false)
const savingAccount = ref(false)
const modelError = ref('')
const modelInvalidField = ref('')
const accountError = ref('')
const activeTab = ref('models')
const rawRouting = ref<LLMModelRouting | null>(null)
const routingRestricted = ref(false)
const studentModelKeys = ref<string[]>([])
const topicPrimaryKey = ref<string | null>(null)
const routeLists = reactive({
  answer_fallback_keys: [] as string[],
  image_keys: [] as string[],
  topic_fallback_keys: [] as string[],
})
const routeListLabels = {
  answer_fallback_keys: '备用答疑',
  image_keys: '图片识别主备链',
  topic_fallback_keys: '备用学科判断',
}
type RouteList = keyof typeof routeLists

function routeOptions(list: RouteList) {
  const keys = list === 'image_keys' ? rawRouting.value?.direct_image_keys : routing.value?.directTextKeys
  const exclude = list === 'topic_fallback_keys' ? topicPrimaryKey.value
    : list === 'answer_fallback_keys' ? routing.value?.defaultKey : null
  return models.value.filter(model =>
    keys?.includes(model.model_key) && !routeLists[list].includes(model.model_key) && model.model_key !== exclude,
  )
}

function moveRoute(list: RouteList, index: number, step: number) {
  const keys = routeLists[list]
  const target = index + step
  if (target >= 0 && target < keys.length) {
    const [key] = keys.splice(index, 1)
    keys.splice(target, 0, key)
  }
}

const savingRouting = ref(false)
const routingError = ref('')

const routing = computed(() => normalizeModelRouting(rawRouting.value, models.value))
const accountsById = computed(() => new Map(accounts.value.map(account => [account.id, account])))
const eligibleRoutingModels = computed(() => models.value.filter(model =>
  routing.value?.directTextKeys.includes(model.model_key),
))

const probeResults = reactive<Record<number, LLMModelProbe>>({})
const probeErrors = reactive<Record<number, string>>({})
const probing = reactive<Record<number, boolean>>({})
const lastDefault = ref('')
const lastDefaultModelId = ref<number | null>(null)
let probeGeneration = 0

const errorIds: Record<string, string> = {
  model_key: 'model-key',
  provider_model: 'upstream-model',
  display_name: 'model-name',
  provider_account_id: 'model-provider',
  user_daily_request_limit: 'daily-requests',
  user_daily_token_limit: 'daily-tokens',
  max_completion_tokens: 'completion-tokens',
  provider_rolling_5h_request_limit: 'rolling-requests',
  provider_weekly_request_limit: 'weekly-requests',
}

const accountDefaults: LLMProviderAccountPayload = {
  provider_name: '',
  display_name: '',
  base_url: '',
  api_key: '',
  account_billing_type: 'pay_as_you_go',
  is_enabled: true,
}
const accountForm = reactive({ ...accountDefaults, api_key: '' })

const modelDefaults = {
  model_key: '',
  display_name: '',
  description: '',
  provider_account_id: 0,
  provider_model: '',
  billing_mode: 'request_count' as 'request_count' | 'token_usage' | 'free_local',
  user_daily_request_limit: 20 as number | undefined,
  user_daily_token_limit: 50000 as number | undefined,
  max_completion_tokens: 1024 as number | undefined,
  provider_rolling_5h_request_limit: undefined as number | undefined,
  provider_weekly_request_limit: undefined as number | undefined,
  count_cache_hit: false,
  capability_vision: false,
  vision_understanding_priority: false,
  is_primary: false,
  is_fallback: false,
  is_enabled: false,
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
  const base = (code[code.length - 1] ?? '')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
  if (!base) return ''
  let key = base
  for (let suffix = 2; modelNames.value.has(key); suffix++) key = `${base}-${suffix}`
  return key
})

const stageReports = computed(() => {
  const map = new Map<number, ModelStageReport>()
  for (const item of models.value) {
    map.set(item.id, describeModelStages(item, routing.value, accountsById.value, modelName))
  }
  return map
})

const blockerReports = computed(() => {
  const map = new Map<number, ModelDeleteBlockerReport>()
  for (const item of models.value) {
    map.set(item.id, describeDeleteBlockers(item, routing.value))
  }
  return map
})

const selectedModelRecord = computed(() => models.value.find(model => model.id === editingModelId.value) ?? null)
const selectedModelBlockers = computed(() => {
  const current = selectedModelRecord.value
  if (!current) return null
  return blockerReports.value.get(current.id) ?? describeDeleteBlockers(current, routing.value)
})
const isEditingLegacyKey = computed(() => Boolean(selectedModelRecord.value && isLegacyModelKey(selectedModelRecord.value.model_key)))
const isModelKeyLocked = computed(() => {
  const current = selectedModelRecord.value
  if (!current) return false
  const report = selectedModelBlockers.value
  if (!report || !report.known) return true
  return report.hasKeyRenameLock
})

const defaultModelRecord = computed(() => {
  const key = routing.value?.defaultKey
  return key ? models.value.find(model => model.model_key === key) ?? null : null
})

function modelName(key: string) {
  return modelNames.value.get(key) ?? (key === 'glm-5.3-flash-chat' ? 'GLM-5.3-Flash' : key)
}

function accountStatusNote(item: LLMModelConfig): string | null {
  const account = accountsById.value.get(item.provider_account_id)
  if (!account) return '供应商账户缺失'
  if (!account.is_enabled) return '供应商账户已停用'
  if (!account.has_api_key) return '供应商 API Key 待配置'
  if (!account.base_url) return '供应商 Base URL 缺失'
  return null
}

function stageReportFor(item: LLMModelConfig): ModelStageReport {
  return stageReports.value.get(item.id) ?? describeModelStages(item, routing.value, accountsById.value, modelName)
}

function blockerReportFor(item: LLMModelConfig): ModelDeleteBlockerReport {
  return blockerReports.value.get(item.id) ?? describeDeleteBlockers(item, routing.value)
}

function uniqueActions(report: ModelDeleteBlockerReport) {
  const seen = new Set<DispositionTarget>()
  const result: { label: string; target: DispositionTarget }[] = []
  for (const entry of report.items) {
    if (!entry.action || seen.has(entry.action.target)) continue
    seen.add(entry.action.target)
    result.push(entry.action)
  }
  return result
}

async function loadData() {
  probeGeneration++
  for (const id of Object.keys(probeResults)) delete probeResults[Number(id)]
  for (const id of Object.keys(probeErrors)) delete probeErrors[Number(id)]
  loading.value = true
  loadError.value = ''
  routingLoadError.value = ''
  try {
    const [accountsRes, modelsRes, usageRes, routingRes] = await Promise.allSettled([
      fetchLLMProviderAccounts(),
      fetchLLMModelConfigs(),
      fetchLLMUsageSummary(),
      fetchLLMModelRouting(),
    ])

    if (accountsRes.status === 'fulfilled') {
      accounts.value = accountsRes.value
    }
    if (modelsRes.status === 'fulfilled') {
      models.value = modelsRes.value
    }
    if (usageRes.status === 'fulfilled') {
      usage.value = usageRes.value
    } else {
      usage.value = []
    }

    if (accountsRes.status === 'rejected' || modelsRes.status === 'rejected') {
      loadError.value = '模型或供应商列表加载失败，请点击刷新重试。'
      toastError('模型管理数据加载失败，请刷新重试')
    }

    if (routingRes.status === 'fulfilled') {
      setRouting(routingRes.value)
    } else {
      rawRouting.value = null
      routingLoadError.value = '路由与删除保护摘要加载失败，当前已降级展示模型列表；删除时仍需确认并由服务端校验。'
    }
  } finally {
    loading.value = false
  }
}

function setRouting(next: LLMModelRouting) {
  rawRouting.value = next
  routingRestricted.value = next.assignments?.student_keys != null
  studentModelKeys.value = (next.assignments?.student_keys ?? []).filter(key => key !== next.default_key)
  topicPrimaryKey.value = next.assignments?.topic_primary_key ?? null
  routeLists.answer_fallback_keys = [...(next.assignments?.answer_fallback_keys ?? [])]
  routeLists.image_keys = [...(next.assignments?.image_keys ?? [])]
  routeLists.topic_fallback_keys = [...(next.assignments?.topic_fallback_keys ?? [])]
}

async function saveRouting() {
  savingRouting.value = true
  routingError.value = ''
  try {
    const updated = await updateLLMModelRouting({
      student_keys: routingRestricted.value && routing.value
        ? [routing.value.defaultKey, ...studentModelKeys.value]
        : null,
      topic_primary_key: topicPrimaryKey.value || null,
      ...routeLists,
      topic_fallback_keys: routeLists.topic_fallback_keys.filter(key => key !== topicPrimaryKey.value),
    })
    setRouting(updated)
    toastSuccess('模型用途已更新')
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
    provider_name: item.provider_name,
    display_name: item.display_name,
    base_url: item.base_url,
    account_billing_type: item.account_billing_type,
    is_enabled: item.is_enabled,
  })
  accountOpen.value = true
}

function clearModelFieldError(field?: string) {
  if (!field || modelInvalidField.value === field) {
    modelInvalidField.value = ''
    modelError.value = ''
  }
}

function addModel() {
  editingModelId.value = null
  modelError.value = ''
  modelInvalidField.value = ''
  const previous = modelForm.provider_account_id
  Object.assign(modelForm, modelDefaults)
  modelForm.provider_account_id = accounts.value.find(account => account.id === previous)?.id
    ?? (accounts.value.length === 1 ? accounts.value[0].id : 0)
  modelOpen.value = true
}

async function editModel(item: LLMModelConfig, focusElementId?: string) {
  editingModelId.value = item.id
  modelError.value = ''
  modelInvalidField.value = ''
  Object.assign(modelForm, {
    model_key: item.model_key,
    display_name: item.display_name,
    description: item.description,
    provider_account_id: item.provider_account_id,
    provider_model: item.provider_model,
    capability_vision: item.capability_vision,
    vision_understanding_priority: item.vision_understanding_priority,
    is_enabled: item.is_enabled,
    is_primary: item.is_primary,
    is_fallback: item.is_fallback,
    billing_mode: item.quota_policy.billing_mode,
    user_daily_request_limit: item.quota_policy.user_daily_request_limit ?? undefined,
    user_daily_token_limit: item.quota_policy.user_daily_token_limit ?? undefined,
    max_completion_tokens: item.quota_policy.max_completion_tokens ?? undefined,
    provider_rolling_5h_request_limit: item.quota_policy.provider_rolling_5h_request_limit ?? undefined,
    provider_weekly_request_limit: item.quota_policy.provider_weekly_request_limit ?? undefined,
    count_cache_hit: item.quota_policy.count_cache_hit,
  })
  modelOpen.value = true
  if (focusElementId) {
    await nextTick()
    const el = document.getElementById(focusElementId)
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el?.focus()
  }
}

async function scrollToSection(sectionId: string, focusElementId?: string) {
  activeTab.value = 'models'
  await nextTick()
  const section = document.getElementById(sectionId)
  section?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  const focusTarget = focusElementId ? document.getElementById(focusElementId) : section
  focusTarget?.focus()
}

async function handleDispositionAction(item: LLMModelConfig | null, target: DispositionTarget) {
  switch (target) {
    case 'edit-primary':
      if (item) {
        await editModel(item, 'model-primary')
      } else if (defaultModelRecord.value) {
        await editModel(defaultModelRecord.value, 'model-primary')
      }
      break
    case 'routing-student':
      modelOpen.value = false
      await scrollToSection('routing-assignments-section', 'routing-restricted-toggle')
      break
    case 'routing-topic':
      modelOpen.value = false
      await scrollToSection('routing-assignments-section', 'topic-primary')
      break
    case 'accounts-tab':
      modelOpen.value = false
      activeTab.value = 'accounts'
      break
  }
}

function restoreDefault() {
  const previous = models.value.find(model => model.model_key === lastDefault.value)
  const replacement = models.value.find(model => model.id === lastDefaultModelId.value)
  if (previous) {
    void editModel(previous, 'model-primary')
    modelForm.is_enabled = true
    modelForm.is_primary = true
  } else if (replacement) {
    void editModel(replacement, 'model-primary')
    modelForm.is_enabled = false
    modelForm.is_primary = false
    modelForm.is_fallback = false
  }
}

function buildModelPayload(): LLMModelConfigPayload {
  const original = selectedModelRecord.value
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
    sort_order: original && original.is_primary === modelForm.is_primary
      ? original.sort_order
      : modelForm.is_primary ? 10 : 100,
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
    ...accountForm,
    display_name: accountForm.display_name.trim(),
    provider_name: accountForm.provider_name.trim(),
    base_url: accountForm.base_url.trim(),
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
      toastSuccess('供应商账户已更新')
    } else {
      const createdAccount = await createLLMProviderAccount({ ...payload, api_key: payload.api_key ?? '' })
      modelForm.provider_account_id = createdAccount.id
      toastSuccess('供应商账户已创建')
    }
    accountOpen.value = false
    resetAccountForm()
    await loadData()
  } catch (error) {
    const detail = isAxiosError(error) ? error.response?.data?.detail : null
    accountError.value = typeof detail === 'string' ? detail : '供应商账户保存失败，请检查字段后重试'
  } finally {
    savingAccount.value = false
  }
}

async function showModelError(message: string, field?: string) {
  modelError.value = message
  modelInvalidField.value = field ?? ''
  await nextTick()
  if (field && errorIds[field]) {
    document.getElementById(errorIds[field])?.focus()
  }
}

function nextDefaultKey(payload: LLMModelConfigPayload) {
  const ordered = models.value
    .filter(model => model.is_enabled && model.capability_text && model.id !== editingModelId.value)
    .map(model => ({
      id: model.id,
      model_key: model.model_key,
      sort_order: model.sort_order,
      is_primary: payload.is_primary ? false : model.is_primary,
    }))
  if (payload.is_enabled && payload.capability_text) {
    ordered.push({
      id: editingModelId.value ?? Number.MAX_SAFE_INTEGER,
      model_key: payload.model_key,
      sort_order: payload.sort_order ?? 100,
      is_primary: !!payload.is_primary,
    })
  }
  ordered.sort((a, b) => Number(b.is_primary) - Number(a.is_primary) || a.sort_order - b.sort_order || a.id - b.id)
  return ordered[0]?.model_key ?? 'glm-5.3-flash-chat'
}

async function submitModel() {
  if (savingModel.value) return
  modelError.value = ''
  modelInvalidField.value = ''
  const payload = buildModelPayload()
  const original = selectedModelRecord.value

  if (!canCreateModel.value) return showModelError('请选择供应商账户', 'provider_account_id')
  if (!payload.provider_model) return showModelError('请填写供应商模型 ID（按供应商接口文档原样填写）', 'provider_model')

  const keyValidationError = validateModelKeyInput(payload.model_key, original?.model_key)
  if (keyValidationError && (original || !payload.model_key)) {
    return showModelError(keyValidationError, 'model_key')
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
    const before = routing.value?.defaultKey
    const after = nextDefaultKey(payload)
    const changesDefault = Boolean(before && before !== after)
    const changesDefaultProvider = Boolean(
      original
      && original.model_key === before
      && payload.model_key === after
      && (original.provider_account_id !== payload.provider_account_id || original.provider_model !== payload.provider_model),
    )
    const replacesBuiltin = Boolean(routing.value?.builtinDefault && payload.is_enabled && payload.model_key === after)
    if (changesDefault || changesDefaultProvider || replacesBuiltin) {
      const currentName = before ? modelName(before) : '内置答疑'
      const nextName = after === payload.model_key ? payload.display_name : modelName(after)
      const routeChange = changesDefaultProvider && original
        ? `${accountNames.value.get(original.provider_account_id)} / ${original.provider_model} → ${accountNames.value.get(payload.provider_account_id)} / ${payload.provider_model}`
        : `${currentName} → ${nextName}`
      const confirmedRoute = await confirmDialog({
        title: '更改默认答疑模型',
        message: `${routeChange}。此设置用于未手选模型的默认答疑。`,
        confirmText: '确认更改',
        cancelText: '返回编辑',
      })
      if (!confirmedRoute) {
        return
      }
    }
    const modelId = editingModelId.value
    const saved = modelId
      ? await updateLLMModelConfig(modelId, payload)
      : await createLLMModelConfig(payload)
    if (changesDefault && before) {
      lastDefault.value = before
      lastDefaultModelId.value = saved.id
    }
    modelOpen.value = false
    toastSuccess(modelId ? '模型配置已更新' : '模型配置已创建')
    await loadData()
  } catch (error) {
    const response = isAxiosError(error) ? error.response : undefined
    if (response?.status === 409 && typeof response.data?.detail === 'string') {
      return response.data.detail === 'Model key already exists'
        ? showModelError('内部模型 Key 已存在，请更换后重试', 'model_key')
        : showModelError(response.data.detail)
    }
    if (response?.status === 404) {
      return showModelError('供应商账户或模型配置已不存在，请刷新后重试', 'provider_account_id')
    }
    if (response?.status === 422) {
      const firstDetail = Array.isArray(response.data?.detail) ? response.data.detail[0] : undefined
      const location = Array.isArray(firstDetail?.loc) ? firstDetail.loc[firstDetail.loc.length - 1] : undefined
      const serverMsg = typeof firstDetail?.msg === 'string' && firstDetail.msg
        ? firstDetail.msg
        : typeof response.data?.detail === 'string'
          ? response.data.detail
          : '模型配置校验失败，请检查对应字段与取值范围'
      return showModelError(serverMsg, typeof location === 'string' ? location : undefined)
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

async function deleteAccount(item: LLMProviderAccount) {
  if (deletingAccountId.value !== null) return
  deletingAccountId.value = item.id
  try {
    const confirmedAccount = await confirmDialog({
      title: '删除供应商账户',
      message: `确认删除供应商账户 ${item.display_name}？系统会检查模型配置和历史引用。`,
      confirmText: '删除',
    })
    if (!confirmedAccount) {
      return
    }
    try {
      await deleteLLMProviderAccount(item.id)
    } catch (error) {
      const response = isAxiosError(error) ? error.response : undefined
      const detail = response?.data?.detail
      toastError(
        response?.status === 409 && typeof detail === 'string'
          ? detail
          : response?.status === 404
            ? '供应商账户已不存在，请刷新列表'
            : '供应商账户删除失败，请稍后重试',
      )
      return
    }
    if (editingAccountId.value === item.id) resetAccountForm()
    toastSuccess('供应商账户已删除')
    await loadData()
  } finally {
    deletingAccountId.value = null
  }
}

async function deleteModel(item: LLMModelConfig) {
  const report = blockerReportFor(item)
  if (report.blocked || deletingModelId.value !== null) return

  deletingModelId.value = item.id
  try {
    const confirmedModel = await confirmDialog({
      title: '删除模型配置',
      message: `确认删除 ${item.display_name}？${report.hasHistoryLock
        ? '将归档模型并保留历史答疑和用量统计。'
        : '将移出模型列表与已分配的备用链、学生菜单。'}`,
      confirmText: '确认删除',
    })
    if (!confirmedModel) {
      return
    }

    try {
      await deleteLLMModelConfig(item.id)
    } catch (error) {
      const detail = isAxiosError(error) ? error.response?.data?.detail : null
      toastError(typeof detail === 'string' ? detail : '无法删除模型，请刷新后重试')
      await loadData()
      return
    }
    delete probeResults[item.id]
    delete probeErrors[item.id]
    if (editingModelId.value === item.id) {
      modelOpen.value = false
    }
    toastSuccess(report.hasHistoryLock ? '模型已归档' : '模型已删除')
    await loadData()
  } finally {
    deletingModelId.value = null
  }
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

    <div v-if="loadError" class="status-banner status-banner--error" role="alert">
      <span>{{ loadError }}</span>
      <button class="ghost-button banner-button" type="button" :disabled="loading" @click="loadData">重试</button>
    </div>

    <div v-if="routingLoadError" class="status-banner status-banner--warn" role="alert">
      <span>{{ routingLoadError }}</span>
      <button class="ghost-button banner-button" type="button" :disabled="loading" @click="loadData">重新获取路由</button>
    </div>

    <section v-if="routing" class="routing-summary" aria-label="当前模型路由总览">
      <div class="summary-item">
        <b>默认答疑</b>
        <span>
          <template v-if="routing.builtinDefault">请先配置默认答疑模型</template>
          <template v-else>
            {{ modelName(routing.defaultKey) }}<template v-if="!routing.directTextKeys.includes(routing.defaultKey)">（账户不可用）</template>
            <template v-for="key in routing.defaultTextChain.filter(key => key !== routing?.defaultKey)" :key="key"> → {{ modelName(key) }}</template>
          </template>
        </span>
        <button
          v-if="defaultModelRecord"
          class="inline-guide-btn"
          type="button"
          @click="handleDispositionAction(defaultModelRecord, 'edit-primary')"
        >编辑默认</button>
      </div>

      <div class="summary-item">
        <b>手选菜单</b>
        <span>{{ routing.studentKeys.length ? routing.studentKeys.map(modelName).join('、') : '未开放' }}</span>
        <button
          class="inline-guide-btn"
          type="button"
          @click="handleDispositionAction(null, 'routing-student')"
        >调整用途</button>
      </div>

      <div class="summary-item">
        <b>输入学科判断</b>
        <span v-if="routing.topicRoutes.length">
          {{ routing.topicRoutes.map(route => modelName(route.model_key) + (route.configured ? '' : '（不可用）')).join(' → ') }}
        </span>
        <span v-else>未分配</span>
        <button
          class="inline-guide-btn"
          type="button"
          @click="handleDispositionAction(null, 'routing-topic')"
        >配置主模型</button>
      </div>

      <div class="summary-item">
        <b>图片识别主备链</b>
        <span>
          <template v-if="routing.imageKeys.length">
            {{ routing.imageKeys.map((key, idx) => `${idx + 1}. ${modelName(key)}`).join(' → ') }}
          </template>
          <template v-else>未分配</template>
        </span>
      </div>

      <button
        v-if="lastDefault && lastDefault !== routing.defaultKey && (modelNames.has(lastDefault) || models.some(model => model.id === lastDefaultModelId))"
        class="ghost-button restore-button"
        type="button"
        @click="restoreDefault"
      >恢复默认为 {{ modelName(lastDefault) }}</button>
    </section>

    <van-tabs v-model:active="activeTab" class="model-tabs">
      <van-tab title="模型" name="models">
        <form
          v-if="routing"
          id="routing-assignments-section"
          class="route-notes route-settings"
          tabindex="-1"
          aria-labelledby="routing-assignments-heading"
          @submit.prevent="saveRouting"
        >
          <h3 id="routing-assignments-heading">模型用途</h3>
          <div class="route-fields">
            <fieldset>
              <legend>学生可选模型</legend>
              <label class="checkbox-label-inline" for="routing-restricted-toggle">
                <input id="routing-restricted-toggle" v-model="routingRestricted" type="checkbox" :disabled="savingRouting" />
                限定可选名单
              </label>
              <div v-if="routingRestricted" class="routing-model-picker" role="group" aria-label="学生可选模型">
                <label
                  v-for="model in eligibleRoutingModels.filter(item => item.model_key !== routing?.defaultKey)"
                  :key="model.model_key"
                  class="checkbox-label-inline"
                >
                  <input
                    v-model="studentModelKeys"
                    type="checkbox"
                    :value="model.model_key"
                    :disabled="savingRouting"
                  />
                  {{ model.display_name }}
                </label>
              </div>
            </fieldset>
            <fieldset>
              <legend><label for="topic-primary">学科判断主模型</label></legend>
              <select id="topic-primary" v-model="topicPrimaryKey" :disabled="savingRouting">
                <option :value="null">未指定主模型</option>
                <option
                  v-if="topicPrimaryKey && !routing.directTextKeys.includes(topicPrimaryKey)"
                  :value="topicPrimaryKey"
                >{{ modelName(topicPrimaryKey) }}（不可用）</option>
                <option v-for="model in eligibleRoutingModels" :key="model.model_key" :value="model.model_key">
                  {{ model.display_name }}
                </option>
              </select>
            </fieldset>
          </div>
          <div class="route-fields">
            <fieldset v-for="(label, list) in routeListLabels" :key="list">
              <legend>{{ label }}</legend>
              <ol v-if="routeLists[list].length" class="ordered-routes">
                <li v-for="(key, index) in routeLists[list]" :key="key">
                  <span>{{ index + 1 }}. {{ modelName(key) }}</span>
                  <div class="route-actions">
                    <button type="button" class="inline-guide-btn" :disabled="savingRouting || index === 0" :aria-label="`上移 ${modelName(key)}`" @click="moveRoute(list, index, -1)">↑</button>
                    <button type="button" class="inline-guide-btn" :disabled="savingRouting || index === routeLists[list].length - 1" :aria-label="`下移 ${modelName(key)}`" @click="moveRoute(list, index, 1)">↓</button>
                    <button type="button" class="inline-guide-btn" :disabled="savingRouting" :aria-label="`移除 ${modelName(key)}`" @click="routeLists[list].splice(index, 1)">移除</button>
                  </div>
                </li>
              </ol>
              <select
                :aria-label="`添加${label}模型`"
                value=""
                :disabled="savingRouting || !routeOptions(list).length"
                @change="event => {
                  const input = event.target as HTMLSelectElement
                  if (input.value) routeLists[list].push(input.value)
                  input.value = ''
                }"
              >
                <option value="">添加模型</option>
                <option v-for="model in routeOptions(list)" :key="model.model_key" :value="model.model_key">
                  {{ model.display_name }}
                </option>
              </select>
            </fieldset>
          </div>
          <p>按顺序逐个尝试，备用可留空，失败即停。图片识别链首位为主模型。手选答疑只尝试同供应商、同模型的其他账户。</p>
          <button type="submit" class="primary-button" :disabled="loading || savingRouting">保存模型用途</button>
          <p v-if="routingError" role="alert" class="danger-text">{{ routingError }}</p>
        </form>

        <p id="probe-scope" class="model-note">
          当前配置与实时连接探测分开展示；「测试连接」仅对单个已保存模型发送合成文本/图片，不会自动变更路由，可能产生少量供应商用量。
        </p>

        <ul v-if="models.length" class="model-list" role="list" aria-label="已配置模型">
          <li v-for="item in models" :key="item.id" class="model-row" :data-model-key="item.model_key">
            <!-- 1. 模型标识与基础配置 -->
            <div class="model-identity">
              <div class="identity-head">
                <strong>{{ item.display_name }}</strong>
                <div class="detail-chip-group">
                  <span class="detail-chip" :class="{ 'detail-chip--success': item.is_enabled }">
                    {{ item.is_enabled ? '已启用' : '已停用' }}
                  </span>
                  <span class="detail-chip">
                    {{ !routing ? '菜单状态待加载' : routing.studentKeys.includes(item.model_key) ? '学生端可选' : '学生端不可选' }}
                  </span>
                </div>
              </div>

              <div class="id-lines">
                <span class="model-meta">
                  供应商账户：{{ accountNames.get(item.provider_account_id) || '供应商账户缺失' }}
                  <span v-if="accountStatusNote(item)" class="warn-pill">{{ accountStatusNote(item) }}</span>
                </span>
                <span class="model-meta">
                  内部 Key：<code>{{ item.model_key }}</code>
                  <span v-if="isLegacyModelKey(item.model_key)" class="legacy-pill">含点旧 Key</span>
                </span>
                <span class="model-meta">
                  供应商 ID：<code class="model-upstream" :title="item.provider_model">{{ item.provider_model }}</code>
                </span>
              </div>
            </div>

            <!-- 2. 当前用途、历史引用与删除保护 -->
            <div class="model-assignment">
              <template v-if="routing">
                <div v-if="stageReportFor(item).hasCurrentUsage" class="stage-list" aria-label="当前答疑阶段用途">
                  <div
                    v-for="entry in stageReportFor(item).stages"
                    :key="`${entry.stage}-${entry.headline}`"
                    class="stage-card"
                    :class="`stage-card--${entry.tone}`"
                  >
                    <div class="stage-head">
                      <span class="stage-badge">{{ entry.stageLabel }}</span>
                      <span class="stage-headline">{{ entry.headline }}</span>
                    </div>
                    <ul class="stage-details" role="list">
                      <li v-for="detail in entry.details" :key="detail">{{ detail }}</li>
                    </ul>
                  </div>
                  <p v-if="stageReportFor(item).hiddenMenuNote" class="subtle-note">
                    {{ stageReportFor(item).hiddenMenuNote }}
                  </p>
                </div>

                <div v-else class="no-usage-box">
                  <span class="detail-chip detail-chip--muted">无当前用途</span>
                  <span class="no-usage-reason">{{ stageReportFor(item).noUsageReason }}</span>
                </div>

                <!-- 独立的历史引用说明 -->
                <div v-if="stageReportFor(item).history" class="history-ref-box" aria-label="历史引用说明">
                  <span class="history-badge">历史引用</span>
                  <div class="history-body">
                    <span>{{ stageReportFor(item).history!.summary }}</span>
                    <span v-if="stageReportFor(item).history!.retryNote" class="history-retry-note">
                      {{ stageReportFor(item).history!.retryNote }}
                    </span>
                  </div>
                </div>
              </template>

              <div v-else class="no-usage-box">
                <span class="detail-chip detail-chip--muted">用途待加载</span>
                <span class="no-usage-reason">路由摘要暂不可用，可先查看或编辑基础配置。</span>
              </div>

              <!-- 结构化删除阻断与安全处置 -->
              <div
                v-if="blockerReportFor(item).blocked"
                :id="`delete-blocker-${item.id}`"
                class="blocker-panel"
                aria-label="删除阻断原因与安全处置"
              >
                <div class="blocker-head">
                  <span class="blocker-title">删除受限（{{ blockerReportFor(item).items.length }} 项）</span>
                  <div class="blocker-chips">
                    <span
                      v-for="blocker in blockerReportFor(item).items"
                      :key="blocker.code"
                      class="blocker-chip"
                      :class="`blocker-chip--${blocker.category}`"
                    >{{ blocker.label }}</span>
                  </div>
                </div>
                <p class="blocker-summary">{{ blockerReportFor(item).summaryDisposition }}</p>
                <div v-if="uniqueActions(blockerReportFor(item)).length" class="blocker-actions">
                  <button
                    v-for="act in uniqueActions(blockerReportFor(item))"
                    :key="`${act.target}-${act.label}`"
                    class="inline-guide-btn"
                    type="button"
                    @click="handleDispositionAction(item, act.target)"
                  >{{ act.label }}</button>
                </div>
                <details class="blocker-details">
                  <summary>查看逐项阻断与处置说明</summary>
                  <ul class="blocker-detail-list" role="list">
                    <li v-for="blocker in blockerReportFor(item).items" :key="blocker.code">
                      <strong>{{ blocker.label }}：</strong>{{ blocker.disposition }}
                    </li>
                  </ul>
                </details>
              </div>
              <p v-else-if="!blockerReportFor(item).known && routing" :id="`delete-blocker-${item.id}`" class="subtle-note">
                {{ blockerReportFor(item).summaryDisposition }}
              </p>
            </div>

            <!-- 3. 操作与独立连接探测结果 -->
            <div class="model-controls">
              <div class="table-action-group">
                <button
                  class="ghost-button"
                  type="button"
                  aria-describedby="probe-scope"
                  :aria-label="`测试连接 ${item.display_name}`"
                  :disabled="probing[item.id]"
                  @click="testModel(item)"
                >{{ probing[item.id] ? '测试中…' : '测试连接' }}</button>
                <button
                  class="ghost-button"
                  type="button"
                  :aria-label="`编辑 ${item.display_name}`"
                  @click="editModel(item)"
                >编辑</button>
                <button
                  class="ghost-button danger-text"
                  type="button"
                  :aria-label="`删除 ${item.display_name}`"
                  :aria-describedby="blockerReportFor(item).blocked || !blockerReportFor(item).known ? `delete-blocker-${item.id}` : undefined"
                  :disabled="blockerReportFor(item).blocked || deletingModelId !== null"
                  @click="deleteModel(item)"
                >{{ blockerReportFor(item).blocked ? '删除受限' : '删除' }}</button>
              </div>

              <div class="probe-panel" role="status" aria-live="polite" :aria-label="`${item.display_name} 连接探测结果`">
                <span class="probe-panel-title">连接探测（手动，与当前配置分开）</span>
                <template v-if="!probing[item.id]">
                  <div class="probe-checks">
                    <span
                      class="probe-pill"
                      :class="`probe-pill--${describeProbeCheck('文本流式', probeResults[item.id]?.text, item.capability_text).tone}`"
                    >
                      <span aria-hidden="true">{{ describeProbeCheck('文本流式', probeResults[item.id]?.text, item.capability_text).symbol }}</span>
                      {{ describeProbeCheck('文本流式', probeResults[item.id]?.text, item.capability_text).label }}
                    </span>
                    <span
                      class="probe-pill"
                      :class="`probe-pill--${describeProbeCheck('图片', probeResults[item.id]?.vision, item.capability_vision).tone}`"
                    >
                      <span aria-hidden="true">{{ describeProbeCheck('图片', probeResults[item.id]?.vision, item.capability_vision).symbol }}</span>
                      {{ describeProbeCheck('图片', probeResults[item.id]?.vision, item.capability_vision).label }}
                    </span>
                  </div>
                  <p v-if="probeErrors[item.id]" class="probe-error-detail">{{ probeErrors[item.id] }}</p>
                  <p v-if="probeResults[item.id]?.text.status === 'failed' && probeResults[item.id]?.text.detail" class="probe-error-detail">
                    文本：{{ probeResults[item.id].text.detail }}
                  </p>
                  <p v-if="probeResults[item.id]?.vision.status === 'failed' && probeResults[item.id]?.vision.detail" class="probe-error-detail">
                    图片：{{ probeResults[item.id].vision.detail }}
                  </p>
                  <p
                    v-if="probeErrors[item.id] || probeResults[item.id]?.text.status === 'failed' || probeResults[item.id]?.vision.status === 'failed'"
                    class="probe-disclaimer"
                  >
                    仅反映本次手动探测，不代表该模型已自动移出当前配置。
                  </p>
                </template>
                <span v-else class="probe-loading">正在测试已保存的配置…</span>
              </div>
            </div>
          </li>
        </ul>
        <p v-else-if="!loading" class="model-note">暂无模型配置。先在供应商页保存账户，再添加模型。</p>

      </van-tab>

      <van-tab title="供应商" name="accounts">
        <ul v-if="accounts.length" class="model-list" role="list" aria-label="供应商账户">
          <li v-for="item in accounts" :key="item.id" class="model-row account-row">
            <div class="model-identity">
              <strong>{{ item.display_name }}</strong>
              <code class="model-upstream">{{ item.base_url }}</code>
            </div>
            <div class="model-assignment">
              <span>{{ item.provider_name }} · {{ item.is_enabled ? '已启用' : '已停用' }}</span>
              <span class="model-meta">{{ item.has_api_key ? 'API Key 已配置（不回显明文）' : 'API Key 待配置' }}</span>
            </div>
            <div class="table-action-group">
              <button class="ghost-button" type="button" :aria-label="`编辑供应商 ${item.display_name}`" @click="editAccount(item)">编辑</button>
              <button
                class="ghost-button danger-text"
                type="button"
                :aria-label="`删除供应商 ${item.display_name}`"
                :disabled="deletingAccountId !== null"
                @click="deleteAccount(item)"
              >删除</button>
            </div>
          </li>
        </ul>
        <p v-else-if="!loading" class="model-note">暂无供应商账户。</p>
      </van-tab>

      <van-tab title="今日用量" name="usage">
        <table v-if="usage.length" class="usage-table" aria-label="今日用量">
          <thead>
            <tr><th scope="col">内部模型 Key</th><th scope="col">计费模式</th><th scope="col">请求数</th><th scope="col">Tokens</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in usage" :key="item.model_key">
              <td>{{ item.model_key }}</td>
              <td>{{ item.billing_mode }}</td>
              <td>{{ item.request_count }}</td>
              <td>{{ item.total_tokens }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="model-note">今日暂无调用。</p>
      </van-tab>
    </van-tabs>

    <!-- 供应商弹窗 -->
    <van-dialog
      :show="accountOpen"
      :title="editingAccountId ? '编辑供应商账户' : '添加供应商'"
      class="model-editor-dialog"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="false"
      :teleport="undefined"
      @update:show="accountOpen = $event"
    >
      <form class="model-editor" @submit.prevent="submitAccount">
        <div class="model-editor-fields">
          <label for="account-name">显示名称</label>
          <input id="account-name" v-model="accountForm.display_name" class="model-input" type="text" maxlength="64" />

          <label for="account-provider">供应商标识</label>
          <input
            id="account-provider"
            v-model="accountForm.provider_name"
            class="model-input"
            type="text"
            maxlength="64"
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
          />

          <label for="account-url">Base URL</label>
          <input
            id="account-url"
            v-model="accountForm.base_url"
            class="model-input"
            type="text"
            maxlength="255"
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
          />

          <label for="account-key">API Key</label>
          <input
            id="account-key"
            v-model="accountForm.api_key"
            class="model-input"
            type="password"
            autocomplete="new-password"
            :placeholder="editingAccountId ? '留空保留现有 Key（服务端不回显明文）' : '输入供应商 API Key'"
          />

          <label for="account-billing">账户计费类型</label>
          <select id="account-billing" v-model="accountForm.account_billing_type" class="model-input model-select">
            <option value="token_plan">Token Plan</option>
            <option value="pay_as_you_go">按量付费</option>
            <option value="local">本地模型</option>
          </select>

          <label for="account-enabled">启用账户</label>
          <input id="account-enabled" v-model="accountForm.is_enabled" type="checkbox" class="model-toggle" />
        </div>
        <p v-if="accountError" class="form-error" role="alert">{{ accountError }}</p>
        <div class="editor-actions">
          <button class="ghost-button" type="button" :disabled="savingAccount" @click="accountOpen = false">取消</button>
          <button class="primary-button" type="submit" :disabled="savingAccount">{{ accountSubmitText }}</button>
        </div>
      </form>
    </van-dialog>

    <!-- 模型编辑弹窗 -->
    <van-dialog
      :show="modelOpen"
      :title="editingModelId ? '编辑模型' : '添加模型'"
      class="model-editor-dialog model-editor-dialog--wide"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="false"
      :teleport="undefined"
      @update:show="modelOpen = $event"
    >
      <form class="model-editor" @submit.prevent="submitModel">
        <div class="model-editor-fields">
          <label for="model-provider">供应商账户</label>
          <select
            id="model-provider"
            v-model="modelForm.provider_account_id"
            class="model-input model-select"
            aria-label="选择供应商"
            @change="clearModelFieldError('provider_account_id')"
          >
            <option
              v-for="account in accounts"
              :key="account.id"
              :value="account.id"
            >{{ account.display_name }}{{ isAccountUsable(account) ? '' : '（未就绪）' }}</option>
          </select>

          <label for="upstream-model">供应商模型 ID</label>
          <div class="field-stack">
            <input
              id="upstream-model"
              v-model="modelForm.provider_model"
              class="model-input"
              type="text"
              maxlength="128"
              autocorrect="off"
              autocapitalize="none"
              spellcheck="false"
              aria-describedby="upstream-model-hint"
              :aria-invalid="modelInvalidField === 'provider_model' ? 'true' : undefined"
              placeholder="例如 Qwen/Qwen3-VL-30B-A3B-Instruct 或 glm-5.3-flash"
              @input="clearModelFieldError('provider_model')"
            />
            <span id="upstream-model-hint" class="field-hint">
              上游请求实际发送的模型 ID，按供应商文档原样填写（可含斜杠、大小写或小数点），与下方系统内部 Key 独立。
            </span>
          </div>

          <label for="model-key">内部模型 Key</label>
          <div class="field-stack">
            <input
              id="model-key"
              v-model="modelForm.model_key"
              class="model-input"
              type="text"
              maxlength="64"
              autocorrect="off"
              autocapitalize="none"
              spellcheck="false"
              :readonly="isModelKeyLocked"
              aria-describedby="model-key-hint"
              :aria-invalid="modelInvalidField === 'model_key' ? 'true' : undefined"
              :placeholder="suggestedKey ? `留空采用 ${suggestedKey}` : '例如 qwen4-max'"
              @input="clearModelFieldError('model_key')"
            />
            <span id="model-key-hint" class="field-hint">
              <template v-if="editingModelId && isEditingLegacyKey">
                当前保留历史含点内部 Key（系统内唯一标识、额度与历史关联依赖稳定 Key，与上方供应商模型 ID 独立）。保持原值可直接编辑其他字段并保存；仅修改 Key 或新增时校验 1–64 位小写字母、数字、下划线或连字符。
              </template>
              <template v-else-if="editingModelId && isModelKeyLocked">
                系统内部唯一标识，已被当前用途或历史记录引用，保持原值锁定；如需变更上游模型请修改上方「供应商模型 ID」。
              </template>
              <template v-else-if="editingModelId">
                系统内部唯一标识（与上方供应商模型 ID 独立）。保持原值可直接保存；若实际修改 Key，须为 1–64 位小写字母、数字、下划线或连字符。
              </template>
              <template v-else>
                系统内部唯一标识（1–64 位小写字母、数字、下划线或连字符），与上方供应商模型 ID 独立。重新添加已归档模型时可填写原 Key；留空将自动建议。
              </template>
            </span>
          </div>

          <label for="model-name">显示名称</label>
          <input
            id="model-name"
            v-model="modelForm.display_name"
            class="model-input"
            type="text"
            maxlength="80"
            :aria-invalid="modelInvalidField === 'display_name' ? 'true' : undefined"
            @input="clearModelFieldError('display_name')"
          />

          <label for="model-description">描述</label>
          <input id="model-description" v-model="modelForm.description" class="model-input" type="text" maxlength="255" />

          <label for="model-billing">计费模式</label>
          <select id="model-billing" v-model="modelForm.billing_mode" class="model-input model-select">
            <option value="request_count">按请求次数</option>
            <option value="token_usage">按 Token</option>
            <option value="free_local">本地免费</option>
          </select>

          <template v-if="modelForm.billing_mode === 'request_count'">
            <label for="daily-requests">每人每日（次）</label>
            <input id="daily-requests" v-model.number="modelForm.user_daily_request_limit" class="model-input model-number" type="number" min="1" />
            <label for="rolling-requests">供应商每 5 小时（次）</label>
            <input id="rolling-requests" v-model.number="modelForm.provider_rolling_5h_request_limit" class="model-input model-number" type="number" min="1" placeholder="留空不限" />
            <label for="weekly-requests">供应商每周（次）</label>
            <input id="weekly-requests" v-model.number="modelForm.provider_weekly_request_limit" class="model-input model-number" type="number" min="1" placeholder="留空不限" />
          </template>
          <template v-if="modelForm.billing_mode === 'token_usage'">
            <label for="daily-tokens">每人每日（Token）</label>
            <input id="daily-tokens" v-model.number="modelForm.user_daily_token_limit" class="model-input model-number" type="number" min="1" />
            <label for="completion-tokens">单次输出（Token）</label>
            <input id="completion-tokens" v-model.number="modelForm.max_completion_tokens" class="model-input model-number" type="number" min="1" />
          </template>

          <label for="model-cache">缓存命中计入额度</label>
          <input id="model-cache" v-model="modelForm.count_cache_hit" type="checkbox" class="model-toggle" />

          <label for="model-enabled">启用模型</label>
          <input id="model-enabled" v-model="modelForm.is_enabled" type="checkbox" class="model-toggle" />

          <label for="model-primary">设为默认答疑</label>
          <input id="model-primary" v-model="modelForm.is_primary" type="checkbox" class="model-toggle" :disabled="!modelForm.is_enabled && !modelForm.is_primary" />

          <label for="model-vision">支持图片理解</label>
          <input id="model-vision" v-model="modelForm.capability_vision" type="checkbox" class="model-toggle" />

          <label for="model-vision-first">选为答疑模型时优先读图</label>
          <input id="model-vision-first" v-model="modelForm.vision_understanding_priority" type="checkbox" class="model-toggle" :disabled="!modelForm.capability_vision" />
        </div>

        <div
          v-if="selectedModelRecord && selectedModelBlockers?.blocked"
          id="dialog-delete-blocker"
          class="blocker-panel blocker-panel--dialog"
        >
          <div class="blocker-head">
            <span class="blocker-title">删除受限（{{ selectedModelBlockers.items.length }} 项）</span>
            <div class="blocker-chips">
              <span
                v-for="blocker in selectedModelBlockers.items"
                :key="blocker.code"
                class="blocker-chip"
                :class="`blocker-chip--${blocker.category}`"
              >{{ blocker.label }}</span>
            </div>
          </div>
          <p class="blocker-summary">{{ selectedModelBlockers.summaryDisposition }}</p>
        </div>

        <p v-if="modelError" class="form-error" role="alert">{{ modelError }}</p>
        <div class="editor-actions">
          <button
            v-if="selectedModelRecord"
            class="ghost-button danger-text"
            type="button"
            :aria-describedby="selectedModelBlockers?.blocked ? 'dialog-delete-blocker' : undefined"
            :disabled="savingModel || deletingModelId !== null || Boolean(selectedModelBlockers?.blocked)"
            @click="deleteModel(selectedModelRecord)"
          >{{ selectedModelBlockers?.blocked ? '删除受限' : '删除模型' }}</button>
          <button class="ghost-button" type="button" :disabled="savingModel" @click="modelOpen = false">取消</button>
          <button class="primary-button" type="submit" :disabled="savingModel">{{ modelSubmitText }}</button>
        </div>
      </form>
    </van-dialog>
  </section>
</template>

<style scoped>
.model-workspace {
  padding: clamp(14px, 2vw, 22px);
}
.model-toolbar,
.model-row {
  display: grid;
  align-items: start;
  gap: 12px;
}
.model-toolbar {
  grid-template-columns: 1fr auto;
  align-items: center;
  margin-bottom: 12px;
}
.model-toolbar h2 {
  margin: 0;
  font-size: 24px;
}
.status-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 9px 12px;
  margin-bottom: 10px;
  border-radius: 8px;
  font-size: 13px;
}
.status-banner--error {
  border: 1px solid #f0c2bc;
  background: #fef2f2;
  color: #991b1b;
}
.status-banner--warn {
  border: 1px solid #ead8a8;
  background: #fdf9eb;
  color: #7c4a03;
}
.banner-button {
  min-height: 36px;
  padding: 4px 10px;
}
.routing-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 18px;
  padding: 10px 12px;
  background: #e9f2ee;
  border: 1px solid #d2e4dc;
  border-radius: 8px;
  color: #203932;
  font-size: 13px;
}
.summary-item {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  min-width: 0;
}
.summary-item b {
  color: #12483b;
}
.inline-guide-btn {
  padding: 2px 8px;
  min-height: 30px;
  border: 1px solid #b8d3c9;
  border-radius: 6px;
  background: #ffffff;
  color: #0f5c52;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.inline-guide-btn:hover {
  background: #eff7f4;
  border-color: #3d3d3d;
}
.inline-guide-btn:focus-visible,
.model-workspace button:focus-visible,
.model-workspace summary:focus-visible,
.route-settings:focus-visible {
  outline: 2px solid #3d3d3d;
  outline-offset: 2px;
}
.restore-button {
  min-height: 36px;
}
.model-note {
  margin: 0 0 8px;
  color: var(--muted, #526178);
  font-size: 13px;
}
.model-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.model-row {
  grid-template-columns: minmax(210px, 0.9fr) minmax(300px, 1.55fr) minmax(220px, 0.95fr);
  padding: 14px 0;
  border-top: 1px solid var(--line, #dce3e8);
}
.account-row {
  grid-template-columns: minmax(200px, 1fr) minmax(180px, 1fr) auto;
}
.model-identity,
.model-assignment,
.model-controls {
  display: grid;
  align-content: start;
  min-width: 0;
  gap: 6px;
}
.identity-head {
  display: grid;
  gap: 6px;
}
.model-identity strong {
  font-size: 16px;
  line-height: 1.3;
}
.id-lines {
  display: grid;
  gap: 3px;
}
.model-meta,
.model-upstream,
.subtle-note {
  color: var(--muted, #526178);
  font-size: 12px;
  overflow-wrap: anywhere;
  line-height: 1.45;
}
.subtle-note {
  margin: 0;
}
.warn-pill,
.legacy-pill {
  display: inline-block;
  margin-left: 4px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
}
.warn-pill {
  background: #fef3c7;
  color: #854d0e;
  border: 1px solid #f3d58d;
}
.legacy-pill {
  background: #edf2f7;
  color: #3d3d3d;
  border: 1px solid #cccccc;
}
.stage-list {
  display: grid;
  gap: 6px;
}
.stage-card {
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid #d9e6e0;
  background: #f7faf8;
  font-size: 12px;
}
.stage-card--warning {
  border-color: #edd9a3;
  background: #fefcf3;
}
.stage-card--muted {
  border-color: #e3e3e3;
  background: #f8fafc;
}
.stage-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin-bottom: 3px;
}
.stage-badge {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: #dff0ea;
  color: #124d42;
  font-weight: 700;
  font-size: 11px;
}
.stage-card--warning .stage-badge {
  background: #fae8b8;
  color: #7c4a03;
}
.stage-headline {
  color: #163e35;
  font-weight: 600;
}
.stage-details {
  margin: 0;
  padding-left: 15px;
  color: #42544f;
  line-height: 1.45;
}
.no-usage-box {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px dashed #cbd5d0;
  border-radius: 6px;
  background: #f9faf9;
}
.no-usage-reason {
  color: var(--muted, #526178);
  font-size: 12px;
}
.history-ref-box {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid #d5dde8;
  background: #f4f7fb;
  font-size: 12px;
  color: #3d3d3d;
}
.history-badge {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e3e3e3;
  color: #262626;
  font-weight: 700;
  font-size: 11px;
}
.history-body {
  display: grid;
  gap: 2px;
  min-width: 0;
  line-height: 1.45;
}
.history-retry-note {
  color: #5b4520;
}
.blocker-panel {
  display: grid;
  gap: 5px;
  padding: 7px 9px;
  border-radius: 6px;
  border: 1px solid #efd5ce;
  background: #fdf7f5;
  font-size: 12px;
}
.blocker-panel--dialog {
  margin-top: 2px;
}
.blocker-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
}
.blocker-title {
  color: #9a2a1e;
  font-weight: 700;
}
.blocker-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.blocker-chip {
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
}
.blocker-chip--active_route {
  background: #fee2e2;
  color: #991b1b;
}
.blocker-chip--settings_fallback {
  background: #fef3c7;
  color: #854d0e;
}
.blocker-chip--history {
  background: #e3e3e3;
  color: #3d3d3d;
}
.blocker-summary {
  margin: 0;
  color: #59322c;
  line-height: 1.45;
}
.blocker-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.blocker-details {
  color: #4b5563;
}
.blocker-details summary {
  cursor: pointer;
  padding: 4px 0;
  font-weight: 600;
  color: #0f5c52;
}
.blocker-detail-list {
  margin: 4px 0 0;
  padding-left: 16px;
  display: grid;
  gap: 3px;
  line-height: 1.45;
}
.probe-panel {
  display: grid;
  gap: 5px;
  padding: 8px 9px;
  border-radius: 8px;
  border: 1px solid #dde4e0;
  background: #fafcfb;
  font-size: 12px;
}
.probe-panel-title {
  color: #4c5c56;
  font-size: 11px;
  font-weight: 700;
}
.probe-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.probe-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}
.probe-pill--passed {
  background: #e7f6ee;
  color: #14532d;
  border: 1px solid #b8e1ca;
}
.probe-pill--failed {
  background: #fef2f2;
  color: #991b1b;
  border: 1px solid #f4c2c2;
}
.probe-pill--untested {
  background: #f2f2f2;
  color: #565656;
  border: 1px solid #cccccc;
}
.probe-error-detail {
  margin: 0;
  color: #b91c1c;
  overflow-wrap: anywhere;
  line-height: 1.4;
}
.probe-disclaimer,
.probe-loading {
  margin: 0;
  color: var(--muted, #526178);
  font-size: 11px;
  line-height: 1.4;
}
.danger-text {
  color: #b91c1c;
}
.model-toolbar button,
.model-controls .table-action-group button,
.account-row button,
.editor-actions button {
  min-height: 44px;
}
.model-controls .table-action-group button,
.account-row button {
  padding: 5px 10px;
}
.route-notes {
  margin-top: 10px;
  font-size: 13px;
  color: var(--muted, #526178);
}
.route-notes summary {
  min-height: 44px;
  display: list-item;
  padding: 10px 0;
  cursor: pointer;
  color: #184a3f;
  font-weight: 600;
}
.route-notes p {
  margin: 4px 0 8px;
  line-height: 1.5;
}
.topic-route-current {
  color: #1b4338;
  font-size: 12px;
}
.checkbox-label-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ink, #20242b);
  font-weight: 600;
}
.model-editor {
  display: flex;
  flex-direction: column;
  max-height: 68vh;
  gap: 8px;
}
.model-editor-fields {
  display: grid;
  grid-template-columns: minmax(120px, auto) minmax(0, 1fr);
  align-items: start;
  gap: 10px 12px;
  min-height: 0;
  overflow: auto;
  padding: 2px 4px;
}
.model-editor-fields > label {
  padding-top: 6px;
  font-weight: 600;
  font-size: 13px;
}
.field-stack {
  display: grid;
  gap: 4px;
  min-width: 0;
}
.field-hint {
  color: var(--muted, #526178);
  font-size: 12px;
  line-height: 1.45;
}
.model-editor .el-select {
  width: 100%;
}
.model-toggle {
  width: 18px;
  height: 18px;
  margin-top: 6px;
  accent-color: #3d3d3d;
}
.form-error {
  margin: 0;
  color: #b91c1c;
  font-size: 13px;
}
.editor-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
  border-top: 1px solid var(--line, #dce3e8);
  padding: 8px 0 0;
}
.route-settings {
  display: grid;
  gap: 0.6rem;
  justify-items: start;
  padding: 10px;
  border: 1px solid var(--line, #dce3e8);
  border-radius: 8px;
  background: #fafcfb;
}
.route-settings h3,
.route-settings p {
  margin: 0;
}
.route-settings h3 {
  font-size: 16px;
  color: var(--ink, #20242b);
}
.route-settings .el-select {
  width: min(100%, 28rem);
}

/* Tablet landscape adaptation: avoid 3 cramped columns when sidebar is expanded */
@media (max-width: 1180px) {
  .model-row {
    grid-template-columns: minmax(210px, 1fr) minmax(260px, 1.35fr);
  }
  .model-controls {
    grid-column: 1 / -1;
    grid-template-columns: auto minmax(260px, 1fr);
    align-items: start;
    gap: 10px 14px;
  }
  .account-row {
    grid-template-columns: minmax(180px, 1fr) minmax(160px, 1fr) auto;
  }
}

@media (max-width: 720px) {
  .model-row,
  .account-row,
  .model-controls {
    grid-template-columns: 1fr;
  }
  .model-editor-fields {
    grid-template-columns: 1fr;
  }
  .model-editor-fields > label {
    padding-top: 0;
  }
}
.route-fields {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 210px), 1fr));
  gap: 8px;
}
.route-fields fieldset {
  min-width: 0;
  margin: 0;
  padding: 5px 8px 8px;
  border: 1px solid #d5e0dc;
  border-radius: 6px;
}
.route-fields legend {
  padding: 0 4px;
  font-weight: 600;
}
.route-fields select {
  max-width: 100%;
  width: 100%;
  min-height: 32px;
  margin-top: 4px;
  padding: 4px 6px;
  border: 1px solid #aebeba;
  border-radius: 4px;
  background: #fff;
  color: inherit;
  font: inherit;
}
.ordered-routes {
  list-style: none;
  padding: 0;
  margin: 0;
}
.ordered-routes li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  min-height: 32px;
  overflow-wrap: anywhere;
}
.route-actions {
  display: flex;
  gap: 3px;
  flex-shrink: 0;
}
.route-actions button {
  min-width: 28px;
  min-height: 28px;
}
@media (pointer: coarse) {
  .route-fields select,
  .route-actions button {
    min-height: 44px;
  }
}

/* ---- Vant 化新增控件样式 ---- */
.model-tabs {
  --van-tabs-bottom-margin: 0;
  margin-bottom: 14px;
}

.usage-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}

.usage-table th,
.usage-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  overflow-wrap: anywhere;
}

.usage-table th {
  color: var(--muted);
  font-weight: 600;
}

.routing-model-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 8px 0;
}

.model-input {
  width: 100%;
  min-height: 40px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
  box-sizing: border-box;
}

.model-input:focus {
  border-color: rgba(51, 65, 85, 0.62);
  outline: none;
  box-shadow: var(--focus-ring);
}

.model-select {
  appearance: auto;
}

.model-number {
  max-width: 200px;
}

.model-editor-dialog {
  width: min(94vw, 560px);
}

.model-editor-dialog--wide {
  width: min(94vw, 660px);
}

.model-editor-dialog :deep(.van-dialog__content) {
  max-height: 76vh;
  overflow-y: auto;
}
</style>
