import assert from 'node:assert/strict'

import type { LLMModelConfig, LLMModelRouting, LLMProviderAccount } from '../src/utils/api.ts'
import {
  describeDeleteBlockers,
  describeModelStages,
  describeProbeCheck,
  isLegacyModelKey,
  normalizeModelRouting,
  validateModelKeyInput,
} from '../src/utils/modelRouting.ts'

const accounts: LLMProviderAccount[] = [
  {
    id: 1,
    provider_name: '302ai',
    display_name: '302.AI',
    base_url: 'https://api.302.ai/v1',
    account_billing_type: 'pay_as_you_go',
    is_enabled: true,
    has_api_key: true,
    created_at: '2026-12-01T00:00:00Z',
  },
  {
    id: 2,
    provider_name: 'minimax',
    display_name: 'MiniMax',
    base_url: 'https://api.minimaxi.com/v1',
    account_billing_type: 'token_plan',
    is_enabled: true,
    has_api_key: true,
    created_at: '2026-12-01T00:00:00Z',
  },
  {
    id: 3,
    provider_name: 'esm',
    display_name: 'ESM',
    base_url: 'https://model-router.edu-aliyun.com/v1',
    account_billing_type: 'pay_as_you_go',
    is_enabled: true,
    has_api_key: true,
    created_at: '2026-12-01T00:00:00Z',
  },
  {
    id: 4,
    provider_name: 'disabled-provider',
    display_name: '已停用供应商',
    base_url: 'https://disabled.example/v1',
    account_billing_type: 'pay_as_you_go',
    is_enabled: false,
    has_api_key: true,
    created_at: '2026-12-01T00:00:00Z',
  },
]

const accountsById = new Map(accounts.map(item => [item.id, item]))

function makeModel(overrides: Partial<LLMModelConfig> & Pick<LLMModelConfig, 'id' | 'model_key' | 'display_name'>): LLMModelConfig {
  return {
    description: '',
    provider_account_id: 1,
    provider_model: overrides.model_key,
    capability_text: true,
    capability_vision: false,
    vision_understanding_priority: false,
    is_enabled: true,
    is_primary: false,
    is_fallback: false,
    sort_order: 100,
    quota_policy: {
      id: overrides.id,
      billing_mode: 'request_count',
      user_daily_request_limit: 50,
      count_cache_hit: false,
      fail_closed_on_store_error: true,
    },
    created_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

const sixModels: LLMModelConfig[] = [
  makeModel({
    id: 1,
    model_key: 'glm-5.3-flash-chat',
    display_name: 'GLM-5.3-Flash',
    provider_account_id: 1,
    provider_model: 'glm-5.3-flash',
    capability_text: true,
    capability_vision: false,
    sort_order: 60,
  }),
  makeModel({
    id: 2,
    model_key: 'qwen3.8-flash-vision',
    display_name: 'Qwen3.8 Flash Vision',
    provider_account_id: 1,
    provider_model: 'qwen3.8-flash-vision',
    capability_text: false,
    capability_vision: true,
    sort_order: 10,
  }),
  makeModel({
    id: 3,
    model_key: 'minimax-m3-1-flash',
    display_name: 'MiniMax M3.1-Flash',
    provider_account_id: 2,
    provider_model: 'MiniMax-M3.1-Flash',
    capability_text: true,
    capability_vision: true,
    vision_understanding_priority: true,
    sort_order: 20,
  }),
  makeModel({
    id: 4,
    model_key: 'qwen3-vl-235b-a22b-vision',
    display_name: 'Qwen3 VL 235B A22B Vision',
    provider_account_id: 1,
    provider_model: 'qwen3-vl-235b-a22b-instruct',
    capability_text: false,
    capability_vision: true,
    sort_order: 30,
  }),
  makeModel({
    id: 5,
    model_key: 'qwen3-vl-30b-a3b-vision',
    display_name: 'Qwen3 VL 30B A3B Vision',
    provider_account_id: 1,
    provider_model: 'Qwen/Qwen3-VL-30B-A3B-Instruct',
    capability_text: false,
    capability_vision: true,
    sort_order: 40,
  }),
  makeModel({
    id: 6,
    model_key: 'esm-qwen3-7-plus',
    display_name: 'ESM Qwen3.7 Plus',
    provider_account_id: 3,
    provider_model: 'qwen/qwen3.7-plus/v2',
    capability_text: true,
    capability_vision: true,
    vision_understanding_priority: false,
    is_primary: true,
    sort_order: 50,
  }),
  makeModel({
    id: 7,
    model_key: 'retired-idle-model',
    display_name: '退役测试模型',
    provider_account_id: 3,
    provider_model: 'legacy/model',
    is_enabled: false,
    sort_order: 90,
  }),
]

const nameMap = new Map(sixModels.map(item => [item.model_key, item.display_name]))
const resolveName = (key: string) => nameMap.get(key) ?? key

const fullRoutingRaw: LLMModelRouting = {
  default_key: 'esm-qwen3-7-plus',
  builtin_default: false,
  default_uses_generic: false,
  generic_models: [],
  student_keys: ['esm-qwen3-7-plus', 'minimax-m3-1-flash'],
  direct_text_keys: ['esm-qwen3-7-plus', 'minimax-m3-1-flash', 'glm-5.3-flash-chat'],
  fallback_keys: [],
  default_text_chain: ['esm-qwen3-7-plus'],
  manual_text_fallback_keys: {
    'esm-qwen3-7-plus': [],
    'minimax-m3-1-flash': [],
    'glm-5.3-flash-chat': [],
  },
  image_keys: [
    'qwen3.8-flash-vision',
    'minimax-m3-1-flash',
    'qwen3-vl-235b-a22b-vision',
    'qwen3-vl-30b-a3b-vision',
    'esm-qwen3-7-plus',
  ],
  image_first_keys: ['minimax-m3-1-flash'],
  image_preferred_keys: ['esm-qwen3-7-plus', 'minimax-m3-1-flash'],
  topic_keys: ['minimax-m3-1-flash', 'glm-5.3-flash-chat'],
  topic_routes: [
    { role: 'primary', model_key: 'minimax-m3-1-flash', source: 'admin', configured: true },
    { role: 'fallback', model_key: 'glm-5.3-flash-chat', source: 'settings', configured: true },
  ],
  delete_blockers: {
    'glm-5.3-flash-chat': ['topic_fallback', 'message_history', 'usage_history'],
    'qwen3.8-flash-vision': ['enabled_vision'],
    'minimax-m3-1-flash': ['student_assignment', 'topic_primary', 'enabled_vision', 'message_history', 'usage_history'],
    'qwen3-vl-235b-a22b-vision': ['enabled_vision'],
    'qwen3-vl-30b-a3b-vision': ['enabled_vision'],
    'esm-qwen3-7-plus': ['student_assignment', 'enabled_primary', 'enabled_vision', 'default_answer', 'message_history', 'usage_history'],
    'retired-idle-model': ['usage_history'],
  },
  assignments: {
    student_keys: ['esm-qwen3-7-plus', 'minimax-m3-1-flash'],
    topic_primary_key: 'minimax-m3-1-flash',
  },
}

const routing = normalizeModelRouting(fullRoutingRaw, sixModels)!

// 1. GLM: topic fallback (settings) + hidden new chat menu + separate history + settings-level blocker
const glmStage = describeModelStages(sixModels[0], routing, accountsById, resolveName)
assert.equal(glmStage.hasCurrentUsage, true)
assert.equal(glmStage.stages.length, 1)
assert.equal(glmStage.stages[0].stage, 'topic')
assert.match(glmStage.stages[0].headline, /备用模型（第 2 顺位）/)
assert.ok(glmStage.stages[0].details.some(line => line.includes('TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY')))
assert.match(glmStage.hiddenMenuNote ?? '', /普通新答疑菜单隐藏/)
assert.ok(glmStage.history?.hasMessage && glmStage.history?.hasUsage)
assert.match(glmStage.history?.retryNote ?? '', /合法重试/)

const glmBlockers = describeDeleteBlockers(sixModels[0], routing)
assert.equal(glmBlockers.blocked, true)
assert.equal(glmBlockers.hasHistoryLock, true)
assert.equal(glmBlockers.hasKeyRenameLock, true)
const topicFallbackBlocker = glmBlockers.items.find(item => item.code === 'topic_fallback')
assert.ok(topicFallbackBlocker)
assert.equal(topicFallbackBlocker.action, undefined, 'settings-level topic_fallback must not link to a fake page')
assert.match(topicFallbackBlocker.disposition, /TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY/)
assert.match(topicFallbackBlocker.disposition, /系统参数/)

// 2. Qwen3.8 Vision: global #1, no text chat, no history
const qwen38Stage = describeModelStages(sixModels[1], routing, accountsById, resolveName)
assert.equal(qwen38Stage.hasCurrentUsage, true)
assert.equal(qwen38Stage.stages.length, 1)
assert.match(qwen38Stage.stages[0].headline, /全局拍照第 1 位/)
assert.equal(qwen38Stage.history, null)
const qwen38Blockers = describeDeleteBlockers(sixModels[1], routing)
assert.equal(qwen38Blockers.blocked, true)
assert.equal(qwen38Blockers.hasKeyRenameLock, false)
assert.equal(qwen38Blockers.items[0].action?.target, 'edit-vision')

// 3. MiniMax: manual text + global #2 + preferred + OCR-first + topic primary (admin)
const miniStage = describeModelStages(sixModels[2], routing, accountsById, resolveName)
assert.equal(miniStage.stages.length, 3)
assert.match(miniStage.stages[0].headline, /手选答疑/)
assert.match(miniStage.stages[1].headline, /全局拍照第 2 位/)
assert.match(miniStage.stages[1].headline, /选中拍照前移/)
assert.match(miniStage.stages[1].headline, /OCR 前视觉/)
assert.match(miniStage.stages[2].headline, /主模型（第 1 顺位）/)
assert.ok(miniStage.stages[2].details.some(line => line.includes('后台「模型用途」分配')))
const miniBlockers = describeDeleteBlockers(sixModels[2], routing)
assert.equal(miniBlockers.items.find(item => item.code === 'topic_primary')?.action?.target, 'routing-topic')

// 4. ESM: default + manual + global #5 + preferred (NOT OCR-first)
const esmStage = describeModelStages(sixModels[5], routing, accountsById, resolveName)
assert.equal(esmStage.stages.length, 2)
assert.match(esmStage.stages[0].headline, /默认答疑（第 1 顺位）/)
assert.match(esmStage.stages[0].headline, /手选答疑/)
assert.match(esmStage.stages[1].headline, /全局拍照第 5 位/)
assert.match(esmStage.stages[1].headline, /默认\/手选拍照前移/)
assert.ok(!esmStage.stages[1].headline.includes('OCR 前视觉'))

// 5. Retired idle model: explicit NO current usage, yet separate history notice
const retiredStage = describeModelStages(sixModels[6], routing, accountsById, resolveName)
assert.equal(retiredStage.hasCurrentUsage, false)
assert.match(retiredStage.noUsageReason ?? '', /模型已停用/)
assert.ok(retiredStage.history?.hasUsage)

// 6. Legacy dotted key validation: exempt exact unchanged legacy key, validate new or edited keys
assert.equal(isLegacyModelKey('glm-5.3-flash-chat'), true)
assert.equal(isLegacyModelKey('qwen3.8-flash-vision'), true)
assert.equal(isLegacyModelKey('esm-qwen3-7-plus'), false)
assert.equal(validateModelKeyInput('glm-5.3-flash-chat', 'glm-5.3-flash-chat'), null)
assert.equal(validateModelKeyInput('qwen3.8-flash-vision', 'qwen3.8-flash-vision'), null)
assert.match(validateModelKeyInput('glm-5.3-flash-chat') ?? '', /内部模型 Key.*供应商模型 ID/)
assert.match(validateModelKeyInput('new.invalid.key', 'qwen3.8-flash-vision') ?? '', /内部模型 Key/)
assert.equal(validateModelKeyInput('valid-new_key-1', 'qwen3.8-flash-vision'), null)

// 7. Probe status display: never call untested a failure
const untestedOff = describeProbeCheck('文本流式', { status: 'untested', detail: '', elapsed_ms: null }, false)
assert.equal(untestedOff.tone, 'untested')
assert.match(untestedOff.label, /未验证（能力未开启）/)
assert.ok(!untestedOff.label.includes('失败'))

const untestedIdle = describeProbeCheck('图片', undefined, true)
assert.equal(untestedIdle.tone, 'untested')
assert.match(untestedIdle.label, /未验证（未手动测试）/)

const failedCheck = describeProbeCheck('图片', { status: 'failed', detail: 'HTTP 400', elapsed_ms: 412 }, true)
assert.equal(failedCheck.tone, 'failed')
assert.match(failedCheck.label, /图片失败 · 412 ms/)

const passedCheck = describeProbeCheck('文本流式', { status: 'passed', detail: '', elapsed_ms: 215 }, true)
assert.equal(passedCheck.tone, 'passed')
assert.match(passedCheck.label, /文本流式已验证 · 215 ms/)

// 8. Legacy backend degradation (missing new routing fields)
const legacyRaw: LLMModelRouting = {
  default_key: 'esm-qwen3-7-plus',
  builtin_default: false,
  default_uses_generic: false,
  generic_models: [],
  student_keys: ['esm-qwen3-7-plus'],
  direct_text_keys: ['esm-qwen3-7-plus'],
  fallback_keys: [],
  image_keys: ['esm-qwen3-7-plus'],
  image_first_keys: [],
  topic_keys: ['minimax-m3-1-flash', 'glm-5.3-flash-chat'],
}
const legacyNorm = normalizeModelRouting(legacyRaw, sixModels)!
assert.equal(legacyNorm.hasStructuredBlockers, false)
assert.deepEqual(legacyNorm.defaultTextChain, ['esm-qwen3-7-plus'])
assert.deepEqual(legacyNorm.imagePreferredKeys, ['esm-qwen3-7-plus'])
assert.equal(legacyNorm.topicRoutes.length, 2)
assert.equal(legacyNorm.topicRoutes[0].source, 'settings')
const degradedBlocker = describeDeleteBlockers(sixModels[0], legacyNorm)
assert.equal(degradedBlocker.known, false)
assert.equal(degradedBlocker.blocked, false)
assert.match(degradedBlocker.summaryDisposition, /服务端最终校验/)

// 9. Manual same-model fallback + generic fallback + disabled-account OCR-first warning
const sameModelFallbackRaw: LLMModelRouting = {
  ...fullRoutingRaw,
  default_uses_generic: true,
  generic_models: ['qwen-plus'],
  default_text_chain: [],
  manual_text_fallback_keys: {
    'minimax-m3-1-flash': ['minimax-backup'],
  },
  image_first_keys: ['disabled-ocr-model'],
}
const disabledOcrModel = makeModel({
  id: 8,
  model_key: 'disabled-ocr-model',
  display_name: '账户停用视觉',
  provider_account_id: 4,
  capability_vision: true,
  vision_understanding_priority: true,
})
const backupModel = makeModel({
  id: 9,
  model_key: 'minimax-backup',
  display_name: 'MiniMax 备用账户',
  provider_account_id: 2,
  is_fallback: true,
})
const specialNorm = normalizeModelRouting(sameModelFallbackRaw, [...sixModels, disabledOcrModel, backupModel])!
const resolveWithSpecial = (key: string) =>
  key === 'minimax-backup' ? 'MiniMax 备用账户' : resolveName(key)
const esmGeneric = describeModelStages(sixModels[5], specialNorm, accountsById, resolveWithSpecial)
assert.match(esmGeneric.stages[0].headline, /回退通用供应商/)
assert.ok(esmGeneric.stages[0].details.some(line => line.includes('qwen-plus')))
const miniWithBackup = describeModelStages(sixModels[2], specialNorm, accountsById, resolveWithSpecial)
assert.ok(miniWithBackup.stages[0].details.some(line => line.includes('MiniMax 备用账户')))
const backupStage = describeModelStages(backupModel, specialNorm, accountsById, resolveWithSpecial)
assert.match(backupStage.stages[0].headline, /手选同模型备用/)
const disabledOcrStage = describeModelStages(disabledOcrModel, specialNorm, accountsById, resolveWithSpecial)
assert.match(disabledOcrStage.stages[0].headline, /OCR 前视觉（账户不可用）/)
assert.equal(disabledOcrStage.stages[0].tone, 'warning')

// 10. A sole fallback keeps its role and is attempted first.
const fallbackRoute = fullRoutingRaw.topic_routes![1]
const fallbackOnlyRaw = {
  ...fullRoutingRaw,
  assignments: { ...fullRoutingRaw.assignments!, topic_primary_key: null },
  topic_keys: [fallbackRoute.model_key],
  topic_routes: [fallbackRoute],
}
const describeGlmTopic = (raw: LLMModelRouting) =>
  describeModelStages(sixModels[0], normalizeModelRouting(raw, sixModels)!, accountsById, resolveName).stages[0]
const soleFallback = describeGlmTopic(fallbackOnlyRaw)
assert.equal(soleFallback.headline, '备用模型（第 1 顺位）')
assert.match(soleFallback.details[0], /首先尝试/)
assert.match(soleFallback.details[1], /TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY/)
const notReady = describeGlmTopic({ ...fallbackOnlyRaw, topic_routes: [{ ...fallbackRoute, configured: false }] })
assert.equal(notReady.headline, soleFallback.headline)
assert.equal(notReady.tone, 'warning')
assert.match(notReady.details[2], /目录账户未就绪/)
const legacySingleton = describeGlmTopic({ ...fallbackOnlyRaw, topic_routes: undefined })
assert.equal(legacySingleton.headline, '配置模型（第 1 顺位）')
assert.match(legacySingleton.details[1], /旧版接口未提供主备角色及来源/)

console.log('PASS modelRouting unit tests (all 10 groups)')
