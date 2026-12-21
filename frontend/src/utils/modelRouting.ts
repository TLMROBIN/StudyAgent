import type {
  LLMModelConfig,
  LLMModelRouting,
  LLMProbeCheck,
  LLMProviderAccount,
  LLMTopicRoute,
} from './api'

interface TopicRoute extends Omit<LLMTopicRoute, 'role' | 'source'> {
  role: LLMTopicRoute['role'] | null
  source: LLMTopicRoute['source'] | null
}

export const INTERNAL_MODEL_KEY_RE = /^[a-z0-9_-]{1,64}$/

export interface NormalizedModelRouting {
  defaultKey: string
  builtinDefault: boolean
  defaultUsesGeneric: boolean
  genericModels: string[]
  studentKeys: string[]
  directTextKeys: string[]
  fallbackKeys: string[]
  defaultTextChain: string[]
  manualTextFallbackKeys: Record<string, string[]>
  imageKeys: string[]
  imageFirstKeys: string[]
  imagePreferredKeys: string[]
  topicKeys: string[]
  topicRoutes: TopicRoute[]
  deleteBlockers: Record<string, string[]> | null
  hasStructuredBlockers: boolean
  hasManualFallbackContract: boolean
  hasTopicRouteContract: boolean
  assignments: {
    student_keys: string[] | null
    topic_primary_key: string | null
  }
}

export interface ModelStageEntry {
  stage: 'text' | 'vision' | 'topic'
  stageLabel: string
  headline: string
  details: string[]
  tone: 'active' | 'warning' | 'muted'
}

export interface ModelHistoryNotice {
  hasMessage: boolean
  hasUsage: boolean
  labels: string[]
  summary: string
  retryNote: string | null
}

export interface ModelStageReport {
  hasCurrentUsage: boolean
  stages: ModelStageEntry[]
  noUsageReason: string | null
  hiddenMenuNote: string | null
  history: ModelHistoryNotice | null
}

export type DispositionTarget =
  | 'edit-primary'
  | 'edit-fallback'
  | 'edit-vision'
  | 'edit-enabled'
  | 'routing-student'
  | 'routing-topic'
  | 'accounts-tab'

export interface DeleteBlockerAction {
  label: string
  target: DispositionTarget
}

export interface DeleteBlockerItem {
  code: string
  label: string
  category: 'active_route' | 'settings_fallback' | 'history'
  disposition: string
  action?: DeleteBlockerAction
}

export interface ModelDeleteBlockerReport {
  known: boolean
  blocked: boolean
  hasHistoryLock: boolean
  hasKeyRenameLock: boolean
  codes: string[]
  items: DeleteBlockerItem[]
  summaryDisposition: string
}

export interface ProbeCheckDisplay {
  tone: 'passed' | 'failed' | 'untested'
  symbol: string
  label: string
  detail: string
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string' && item.length > 0)
}

export function isLegacyModelKey(key: string): boolean {
  return Boolean(key) && !INTERNAL_MODEL_KEY_RE.test(key)
}

export function validateModelKeyInput(nextKey: string, originalKey?: string): string | null {
  const normalized = nextKey.trim()
  if (!normalized) {
    return '请填写内部模型 Key（或先填写供应商模型 ID 以自动建议）'
  }
  if (originalKey !== undefined && normalized === originalKey) {
    return null
  }
  if (!INTERNAL_MODEL_KEY_RE.test(normalized)) {
    return '内部模型 Key 仅用于系统内部标识、额度与历史关联（与供应商模型 ID 独立）。新增或修改时需为 1–64 位小写字母、数字、下划线或连字符。'
  }
  return null
}

export function isAccountUsable(account?: LLMProviderAccount | null): boolean {
  return Boolean(account && account.is_enabled && account.base_url && account.has_api_key)
}

export function normalizeModelRouting(
  raw: LLMModelRouting | null | undefined,
  models: LLMModelConfig[] = [],
): NormalizedModelRouting | null {
  if (!raw || typeof raw !== 'object') return null

  const defaultKey = typeof raw.default_key === 'string' ? raw.default_key : ''
  const builtinDefault = Boolean(raw.builtin_default)
  const defaultUsesGeneric = Boolean(raw.default_uses_generic)
  const genericModels = asStringArray(raw.generic_models)
  const studentKeys = asStringArray(raw.student_keys)
  const directTextKeys = asStringArray(raw.direct_text_keys)
  const fallbackKeys = asStringArray(raw.fallback_keys)
  const imageKeys = asStringArray(raw.image_keys)
  const imageFirstKeys = asStringArray(raw.image_first_keys)
  const topicKeys = asStringArray(raw.topic_keys)
  const assignments = {
    student_keys: Array.isArray(raw.assignments?.student_keys)
      ? asStringArray(raw.assignments?.student_keys)
      : null,
    topic_primary_key: typeof raw.assignments?.topic_primary_key === 'string' && raw.assignments.topic_primary_key
      ? raw.assignments.topic_primary_key
      : null,
  }

  const defaultTextChain = Array.isArray(raw.default_text_chain)
    ? asStringArray(raw.default_text_chain)
    : defaultUsesGeneric
      ? []
      : [
          ...(defaultKey && directTextKeys.includes(defaultKey) ? [defaultKey] : []),
          ...fallbackKeys.filter(key => key !== defaultKey),
        ]

  const hasManualFallbackContract = Boolean(
    raw.manual_text_fallback_keys && typeof raw.manual_text_fallback_keys === 'object',
  )
  const manualTextFallbackKeys: Record<string, string[]> = {}
  if (hasManualFallbackContract && raw.manual_text_fallback_keys) {
    for (const [key, list] of Object.entries(raw.manual_text_fallback_keys)) {
      manualTextFallbackKeys[key] = asStringArray(list)
    }
  }

  const imagePreferredKeys = Array.isArray(raw.image_preferred_keys)
    ? asStringArray(raw.image_preferred_keys)
    : models
        .filter(model =>
          model.is_enabled
          && model.capability_vision
          && directTextKeys.includes(model.model_key)
          && (model.model_key === defaultKey || studentKeys.includes(model.model_key)),
        )
        .map(model => model.model_key)

  const hasTopicRouteContract = Array.isArray(raw.topic_routes)
  const topicRoutes: TopicRoute[] = hasTopicRouteContract && raw.topic_routes
    ? raw.topic_routes.filter((item): item is LLMTopicRoute =>
        Boolean(item && typeof item.model_key === 'string' && (item.role === 'primary' || item.role === 'fallback')),
      )
    : topicKeys.slice(0, 2).map((key, index) => ({
        role: index > 0 ? 'fallback' : topicKeys.length > 1 || assignments.topic_primary_key === key ? 'primary' : null,
        model_key: key,
        source: assignments.topic_primary_key === key ? 'admin' : topicKeys.length > 1 ? 'settings' : null,
        configured: directTextKeys.includes(key),
      }))

  const hasStructuredBlockers = Boolean(
    raw.delete_blockers && typeof raw.delete_blockers === 'object' && !Array.isArray(raw.delete_blockers),
  )
  let deleteBlockers: Record<string, string[]> | null = null
  if (hasStructuredBlockers && raw.delete_blockers) {
    deleteBlockers = {}
    for (const [key, reasons] of Object.entries(raw.delete_blockers)) {
      deleteBlockers[key] = asStringArray(reasons)
    }
  }

  return {
    defaultKey,
    builtinDefault,
    defaultUsesGeneric,
    genericModels,
    studentKeys,
    directTextKeys,
    fallbackKeys,
    defaultTextChain,
    manualTextFallbackKeys,
    imageKeys,
    imageFirstKeys,
    imagePreferredKeys,
    topicKeys,
    topicRoutes,
    deleteBlockers,
    hasStructuredBlockers,
    hasManualFallbackContract,
    hasTopicRouteContract,
    assignments,
  }
}

export function topicSourceLabel(source: TopicRoute['source'], role: TopicRoute['role']): string {
  if (role === null) return '旧版接口未提供主备角色及来源'
  if (source === 'admin') {
    return '后台「模型用途」分配'
  }
  const envName = role === 'primary'
    ? 'TOPIC_CLASSIFIER_PRIMARY_MODEL_KEY'
    : 'TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY'
  return `部署环境配置（${envName}）`
}

export function describeModelStages(
  item: LLMModelConfig,
  routing: NormalizedModelRouting | null,
  accountsById: Map<number, LLMProviderAccount>,
  resolveName: (key: string) => string,
): ModelStageReport {
  if (!routing) {
    return {
      hasCurrentUsage: false,
      stages: [],
      noUsageReason: null,
      hiddenMenuNote: null,
      history: null,
    }
  }

  const key = item.model_key
  const account = accountsById.get(item.provider_account_id)
  const accountReady = isAccountUsable(account)
  const stages: ModelStageEntry[] = []

  // 1. 文字答疑阶段
  const isDefault = key === routing.defaultKey
  const defaultChainIndex = routing.defaultTextChain.indexOf(key)
  const isStudentSelectable = routing.studentKeys.includes(key)
  const hasDirectText = routing.directTextKeys.includes(key)
  const manualBackupsForThis = routing.manualTextFallbackKeys[key] ?? []
  const manualBackupTargets = Object.entries(routing.manualTextFallbackKeys)
    .filter(([, backups]) => backups.includes(key))
    .map(([targetKey]) => targetKey)

  const textParts: string[] = []
  const textDetails: string[] = []
  let textTone: 'active' | 'warning' | 'muted' = 'active'

  if (isDefault) {
    if (routing.defaultUsesGeneric) {
      textParts.push('默认答疑（直连不可用，回退通用供应商）')
      textDetails.push(
        routing.genericModels.length
          ? `未手选模型时由通用供应商兜底：${routing.genericModels.join(' → ')}`
          : '未手选模型时触发通用供应商回退（当前未配置可用通用供应商）',
      )
      textTone = 'warning'
    } else {
      textParts.push('默认答疑（第 1 顺位）')
      const defaultFallbacks = routing.defaultTextChain.slice(1)
      textDetails.push(
        defaultFallbacks.length
          ? `未手选模型时优先调用；无输出时依次回退文字备用：${defaultFallbacks.map(resolveName).join(' → ')}`
          : '未手选模型时调用；当前无默认文字备用',
      )
    }
  } else if (defaultChainIndex > 0) {
    textParts.push(`默认文字备用（第 ${defaultChainIndex + 1} 顺位）`)
    textDetails.push(`默认答疑（${resolveName(routing.defaultKey)}）失败或无输出时按序接替`)
  }

  if (isStudentSelectable) {
    textParts.push('手选答疑')
    if (!hasDirectText) {
      textDetails.push('学生菜单可见，但当前直连账户不可用，调用将按路由回退')
      textTone = 'warning'
    } else if (routing.hasManualFallbackContract) {
      textDetails.push(
        manualBackupsForThis.length
          ? `手选同模型备用：${manualBackupsForThis.map(resolveName).join(' → ')}（仅同供应商同上游模型的其他账户）`
          : '手选无同模型备用（失败不会切换到其他模型）',
      )
    }
  }

  if (manualBackupTargets.length > 0) {
    textParts.push('手选同模型备用')
    textDetails.push(
      `当学生手选 ${manualBackupTargets.map(resolveName).join('、')} 且原账户失败时，作为同供应商同上游模型备用接替`,
    )
  }

  if (textParts.length > 0) {
    stages.push({
      stage: 'text',
      stageLabel: '文字答疑',
      headline: textParts.join(' · '),
      details: textDetails,
      tone: textTone,
    })
  }

  // 2. 拍照读图阶段
  const visionRank = routing.imageKeys.indexOf(key)
  const isPreferredVision = routing.imagePreferredKeys.includes(key)
  const isOcrFirst = routing.imageFirstKeys.includes(key)
  const visionParts: string[] = []
  const visionDetails: string[] = []
  let visionTone: 'active' | 'warning' | 'muted' = 'active'

  if (visionRank >= 0) {
    visionParts.push(`全局拍照第 ${visionRank + 1} 位`)
    visionDetails.push(
      visionRank === 0
        ? '全局读图默认首选（若当前答疑所选模型支持视觉，对方可前移）；失败、空响应或未收到图时顺延后续候选'
        : '前序读图候选失败、空响应或未收到图时按全局顺位补位',
    )
  }

  if (isPreferredVision) {
    visionParts.push(isDefault ? '默认/手选拍照前移' : '选中拍照前移')
    visionDetails.push('作为当前答疑模型拍照时排至读图列表最前')
  }

  if (isOcrFirst) {
    if (accountReady) {
      visionParts.push('OCR 前视觉')
      visionDetails.push('支持视觉优先的学科且选中本模型时，可早于本地 OCR 直接读图')
    } else {
      visionParts.push('OCR 前视觉（账户不可用）')
      visionDetails.push('已勾选 OCR 前视觉开关，但供应商账户停用或未配密钥，当前未生效')
      visionTone = 'warning'
    }
  }

  if (visionParts.length === 0 && item.is_enabled && item.capability_vision) {
    if (!accountReady) {
      visionParts.push('图片能力已开（账户不可用）')
      visionDetails.push('供应商账户停用或缺少密钥，未进入全局拍照候选链')
      visionTone = 'warning'
    } else {
      visionParts.push('拍照候选已去重合并')
      visionDetails.push('与同供应商、同地址、同上游模型的更前候选去重，不单独占位')
      visionTone = 'muted'
    }
  }

  if (visionParts.length > 0) {
    stages.push({
      stage: 'vision',
      stageLabel: '拍照读图',
      headline: visionParts.join(' · '),
      details: visionDetails,
      tone: visionTone,
    })
  }

  // 3. 输入学科判断阶段
  const topicIndex = routing.topicRoutes.findIndex(route => route.model_key === key)
  const route = routing.topicRoutes[topicIndex]
  if (route) {
    const roleLabel = route.role === 'primary' ? '主模型' : route.role === 'fallback' ? '备用模型' : '配置模型'
    const sourceText = topicSourceLabel(route.source, route.role)
    const configText = route.configured
      ? '目录账户已配置（不代表实时配额或在线健康）'
      : '目录账户未就绪（模型未启用、不支持文本或账户不可用）'
    stages.push({
      stage: 'topic',
      stageLabel: '输入学科判断',
      headline: `${roleLabel}（第 ${topicIndex + 1} 顺位）`,
      details: [
        topicIndex === 0
          ? '触发：规则与本地模型未判定时首先尝试'
          : '触发：学科判断主模型不可用或失败时兜底',
        `配置来源：${sourceText}`,
        `配置状态：${configText}`,
      ],
      tone: route.configured ? 'active' : 'warning',
    })
  }

  // 历史引用独立说明（来自 delete_blockers，与当前实时用途分开）
  const blockers = routing.deleteBlockers?.[key] ?? []
  const hasMessage = blockers.includes('message_history')
  const hasUsage = blockers.includes('usage_history')
  let history: ModelHistoryNotice | null = null
  if (hasMessage || hasUsage) {
    const labels = [
      ...(hasMessage ? ['历史答疑消息'] : []),
      ...(hasUsage ? ['历史用量记录'] : []),
    ]
    const retryNote = item.is_enabled && item.capability_text && !isStudentSelectable && !isDefault
      ? '普通新答疑菜单已隐藏；既有失败请求仍可能按原选模合法重试，停用将影响历史重试。'
      : null
    history = {
      hasMessage,
      hasUsage,
      labels,
      summary: `存在${labels.join('、')}（仅历史保留，不等同当前实时用途；退役请采用停用并保留原行与内部 Key）`,
      retryNote,
    }
  }

  // 只有真正进入实时路由（排除仅账户不可用/去重告警？不，账户不可用且开启图片也提醒配置，但不算有效可用）
  const hasActiveRouting =
    isDefault
    || defaultChainIndex > 0
    || isStudentSelectable
    || manualBackupTargets.length > 0
    || visionRank >= 0
    || isPreferredVision
    || isOcrFirst
    || topicIndex >= 0

  let noUsageReason: string | null = null
  if (!hasActiveRouting) {
    if (!item.is_enabled) {
      noUsageReason = '模型已停用，不参与文字答疑、拍照读图或输入学科判断。'
    } else if (!accountReady) {
      noUsageReason = '供应商账户停用或未配密钥，当前未进入任何实时路由。'
    } else {
      noUsageReason = '当前未分配到文字答疑、拍照读图或输入学科判断。'
    }
  }

  const hiddenMenuNote = hasActiveRouting && textParts.length === 0 && !isStudentSelectable
    ? (item.capability_text
        ? '普通新答疑菜单隐藏（当前不用于学生新发起文字答疑）'
        : '不支持纯文本答疑（学生文字菜单不可选）')
    : null

  return {
    hasCurrentUsage: hasActiveRouting,
    stages,
    noUsageReason,
    hiddenMenuNote,
    history,
  }
}

export function describeDeleteBlockers(
  item: LLMModelConfig,
  routing: NormalizedModelRouting | null,
): ModelDeleteBlockerReport {
  if (!routing || !routing.hasStructuredBlockers || !routing.deleteBlockers) {
    return {
      known: false,
      blocked: false,
      hasHistoryLock: false,
      hasKeyRenameLock: false,
      codes: [],
      items: [],
      summaryDisposition: '未获取到结构化删除阻断信息；点击删除仍需弹窗确认并由服务端最终校验。',
    }
  }

  const key = item.model_key
  const codes = routing.deleteBlockers[key] ?? []
  const primaryTopicRoute = routing.topicRoutes.find(route => route.role === 'primary' && route.model_key === key)

  const items: DeleteBlockerItem[] = codes.map((code) => {
    switch (code) {
      case 'default_answer':
        return {
          code,
          label: '当前默认答疑',
          category: 'active_route',
          disposition: '请先将其他可用文本模型设为默认答疑，或停用本模型让系统按序重选默认。',
          action: { label: '去编辑默认设置', target: 'edit-primary' },
        }
      case 'enabled_primary':
        return {
          code,
          label: '已启用默认标记',
          category: 'active_route',
          disposition: '先在本模型「编辑」中取消勾选「设为默认答疑」（或指定新默认）并保存。',
          action: { label: '去编辑取消默认', target: 'edit-primary' },
        }
      case 'enabled_fallback':
        return {
          code,
          label: '已启用备用标记',
          category: 'active_route',
          disposition: '先在本模型「编辑」中取消勾选「设为答疑备用」并保存。',
          action: { label: '去编辑取消备用', target: 'edit-fallback' },
        }
      case 'enabled_vision':
        return {
          code,
          label: '已启用图片理解',
          category: 'active_route',
          disposition: '确认仍有其他可用拍照候选后，在「编辑」中取消「支持图片理解」或停用本模型。',
          action: { label: '去编辑图片能力', target: 'edit-vision' },
        }
      case 'student_assignment':
        return {
          code,
          label: '学生可选名单',
          category: 'active_route',
          disposition: '前往本页下方「模型用途」，将其移出学生可选模型列表并保存。',
          action: { label: '前往模型用途', target: 'routing-student' },
        }
      case 'topic_primary': {
        const isAdminSource = primaryTopicRoute?.source === 'admin'
        return {
          code,
          label: isAdminSource ? '学科判断主模型（后台）' : '学科判断主模型（设置级）',
          category: isAdminSource ? 'active_route' : 'settings_fallback',
          disposition: isAdminSource
            ? '前往本页下方「模型用途」将「学科判断主模型」切换为其他模型或清空后保存。'
            : '当前由部署环境变量 TOPIC_CLASSIFIER_PRIMARY_MODEL_KEY 指定（不在「系统参数」页），可在服务端部署配置修改，或前往本页「模型用途」显式指定其他主模型覆盖。',
          action: { label: isAdminSource ? '前往调整学科主模型' : '前往模型用途覆盖', target: 'routing-topic' },
        }
      }
      case 'topic_fallback':
        return {
          code,
          label: '学科判断备用（设置级）',
          category: 'settings_fallback',
          disposition: '由服务端部署环境变量 TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY 控制，无法在本页或「系统参数」页直接修改；须调整部署环境变量并重启后端，再确认新备用可用。',
        }
      case 'message_history':
        return {
          code,
          label: '历史答疑消息',
          category: 'history',
          disposition: '历史答疑消息受保护不可硬删除；请先迁出当前用途，再取消「启用模型」作为停用退役（保留原行与内部 Key）。',
          action: item.is_enabled ? { label: '去编辑停用退役', target: 'edit-enabled' } : undefined,
        }
      case 'usage_history':
        return {
          code,
          label: '历史用量记录',
          category: 'history',
          disposition: '历史用量/结算记录受保护不可硬删除；请先迁出当前用途，再通过停用完成退役归档并保留原 Key。',
          action: item.is_enabled ? { label: '去编辑停用退役', target: 'edit-enabled' } : undefined,
        }
      default:
        return {
          code,
          label: `受保护引用（${code}）`,
          category: 'active_route',
          disposition: '当前存在后端保护引用，请先核查相关路由或历史配置。',
        }
    }
  })

  const hasHistoryLock = codes.includes('message_history') || codes.includes('usage_history')
  const hasSettingsLock = codes.includes('topic_fallback')
    || (codes.includes('topic_primary') && primaryTopicRoute?.source === 'settings')
  const hasKeyRenameLock = hasHistoryLock
    || codes.includes('student_assignment')
    || codes.includes('topic_primary')
    || codes.includes('topic_fallback')

  let summaryDisposition = '无路由与历史引用，可按需弹窗确认后删除（删除仍由服务端二次校验）。'
  if (hasHistoryLock && hasSettingsLock) {
    summaryDisposition = '存在历史引用与部署设置级引用，不可硬删除；退役请先调整部署环境变量与当前用途，再停用并保留原行与内部 Key。'
  } else if (hasHistoryLock) {
    summaryDisposition = '存在历史记录引用，不可硬删除；安全处置请先迁出当前用途，再停用本模型作为退役归档（保留原行与内部 Key）。'
  } else if (hasSettingsLock) {
    summaryDisposition = '存在部署设置级学科判断引用，须先在部署环境变量变更后再停用或删除。'
  } else if (codes.length > 0) {
    summaryDisposition = '当前仍承担实时路由或启用保护，请先按下方指引移出用途或停用后再删除。'
  }

  return {
    known: true,
    blocked: codes.length > 0,
    hasHistoryLock,
    hasKeyRenameLock,
    codes,
    items,
    summaryDisposition,
  }
}

export function describeProbeCheck(
  name: string,
  check: LLMProbeCheck | undefined,
  capabilityEnabled: boolean,
): ProbeCheckDisplay {
  if (check?.status === 'passed') {
    const ms = typeof check.elapsed_ms === 'number' ? ` · ${check.elapsed_ms} ms` : ''
    return {
      tone: 'passed',
      symbol: '✓',
      label: `${name}已验证${ms}`,
      detail: check.detail || '',
    }
  }
  if (check?.status === 'failed') {
    const ms = typeof check.elapsed_ms === 'number' ? ` · ${check.elapsed_ms} ms` : ''
    return {
      tone: 'failed',
      symbol: '✕',
      label: `${name}失败${ms}`,
      detail: check.detail || '探测失败，请检查供应商账户与上游模型 ID',
    }
  }
  const suffix = !capabilityEnabled
    ? '（能力未开启）'
    : check?.detail
      ? `（${check.detail}）`
      : '（未手动测试）'
  return {
    tone: 'untested',
    symbol: '—',
    label: `${name}未验证${suffix}`,
    detail: '',
  }
}
