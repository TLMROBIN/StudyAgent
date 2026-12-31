<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  api,
  distillTeacherAgentRole,
  fetchAgentRolePilot,
  fetchAgentRoles,
  importAgentRoleDefaults,
  TEACHER_ROLE_DISCLOSURE,
  updateAgentRolePilot,
  type AgentRoleAdmin,
  type AgentRoleKind,
  type AgentRoleMoment,
  type AgentRolePilotRead,
  type AgentRolePraiseMode,
  type AgentRoleRevision,
  type AgentRoleStyleConfig,
  type AgentRoleStyleKey,
  type AgentRoleTeacherDistillRead,
} from '../utils/api'

const SUBJECTS = ['语文', '数学', '英语', '物理', '化学', '生物', '政治', '历史', '地理']
const PILOT_SUBJECT_OPTIONS = ['物理']

const TONES = [
  { value: 'warm', label: '亲切耐心' },
  { value: 'rigorous', label: '严谨克制' },
  { value: 'humorous', label: '轻松幽默' },
  { value: 'calm', label: '沉稳平和' },
  { value: 'poetic', label: '富有画面' },
]
const PACES = [
  { value: 'concise_steps', label: '短步骤推进' },
  { value: 'guided_questions', label: '循序追问' },
  { value: 'intuition_then_concept', label: '先直觉后概念' },
  { value: 'example_then_summary', label: '先例子后归纳' },
]
const ANALOGIES = [
  { value: 'daily_life', label: '日常生活' },
  { value: 'experiment', label: '实验情境' },
  { value: 'thought_experiment', label: '思想实验' },
  { value: 'literary_imagery', label: '文学意象' },
  { value: 'historical_context', label: '历史情境' },
  { value: 'minimal', label: '尽量少用类比' },
]
const TRAITS = [
  { value: 'simple_analogies', label: '简单类比' },
  { value: 'student_restate', label: '请学生复述' },
  { value: 'evidence_first', label: '证据优先' },
  { value: 'thought_experiments', label: '思想实验' },
  { value: 'literary_imagery', label: '文学画面' },
  { value: 'concise_language', label: '简洁表达' },
  { value: 'gentle_humor', label: '温和幽默' },
]
const STYLE_KEYS: ReadonlyArray<{ value: AgentRoleStyleKey; label: string; summary: string }> = [
  { value: 'warm_partner_v2', label: '暖心鼓励搭档（warm_partner_v2）', summary: '爱夸过程 · 零压力' },
  { value: 'stoic_sharp_v2', label: '冷面点睛高手（stoic_sharp_v2）', summary: '极简省流 · 直击要害' },
  { value: 'feynman_inspired_v2', label: '费曼式（feynman_inspired_v2）', summary: '生活直觉 · 拆穿术语' },
  { value: 'blazing_senpai_v2', label: '燃系实验社前辈（blazing_senpai_v2）', summary: '元气打气 · 原创人设' },
]
const KINDS: ReadonlyArray<{ value: AgentRoleKind; label: string }> = [
  { value: 'general', label: '通用搭档（general）' },
  { value: 'historical', label: '学科启发（historical）' },
  { value: 'anime_original', label: '原创校园（anime_original）' },
  { value: 'anime', label: '二次元风格（anime）' },
  { value: 'teacher_sim', label: '教师风格模拟（teacher_sim）' },
]
const PRAISE_MODES: ReadonlyArray<{ value: AgentRolePraiseMode; label: string }> = [
  { value: 'warm_process', label: '温暖夸过程（warm_process）' },
  { value: 'balanced', label: '均衡简短（balanced）' },
  { value: 'sparse_sharp', label: '克制点睛（sparse_sharp）' },
]
const MOMENT_FIELDS: ReadonlyArray<{ key: AgentRoleMoment; label: string; placeholder: string }> = [
  { key: 'stuck', label: '卡壳（stuck）', placeholder: '承接困难，把问题降到圈对象、找条件或画一根箭头。' },
  { key: 'partial_win', label: '猜对半步（partial_win）', placeholder: '点出有证据的中间步，留下一步给学生。' },
  { key: 'misconception', label: '概念混淆（misconception）', placeholder: '指出混淆的两个量，问一个短反例。' },
  { key: 'answer_seeking', label: '轻度索答（answer_seeking）', placeholder: '接住焦虑，给一个当前阶段允许的小台阶。' },
  { key: 'aha_moment', label: '自悟收尾（aha_moment）', placeholder: '确认学生说出的具体依据，必要时请他一句话复述。' },
]

const KIND_LABELS: Record<string, string> = {
  general: '通用搭档',
  historical: '学科启发',
  anime_original: '原创校园',
  anime: '二次元',
  teacher_sim: '教师模拟',
}

const PRESET_DEFAULTS: Record<AgentRoleStyleKey, {
  persona_voice: string
  knowledge_lens: string
  praise_mode: AgentRolePraiseMode
  rolex_moments: Partial<Record<AgentRoleMoment, string>>
}> = {
  warm_partner_v2: {
    persona_voice: '像耐心同桌，先接住卡壳，再用短问句陪学生做下一小步。',
    knowledge_lens: '用公交刹车、推车等日常经验核查受力与运动的区别，点明类比对应量。',
    praise_mode: 'warm_process',
    rolex_moments: { stuck: '先承接卡住的地方，再请学生在题图上圈一个研究对象。' },
  },
  stoic_sharp_v2: {
    persona_voice: '冷静、短句、不寒暄。先指出思路中唯一关键断点，再问证据。',
    knowledge_lens: '优先审查对象、方向、约束与量纲。让学生用一个反例排除错误直觉。',
    praise_mode: 'sparse_sharp',
    rolex_moments: { misconception: '用短句划清两个量的定义，直接问哪个条件能够区分它们。' },
  },
  feynman_inspired_v2: {
    persona_voice: '用白话拆开术语，让学生说清在现实里会观察到什么。',
    knowledge_lens: '用抛球、推箱子的反事实对照检验直觉，再请学生用自己的话说明因果。',
    praise_mode: 'balanced',
    rolex_moments: { aha_moment: '请学生脱离公式名，用一句白话说明改变条件后会观察到什么。' },
  },
  blazing_senpai_v2: {
    persona_voice: '原创实验社学伴，可用一句元气开场，接下来像实验记录一样干净准确。',
    knowledge_lens: '先问要观测哪个量，再隔离一个变量。用滑轨、小车或计时实验检验预期。',
    praise_mode: 'balanced',
    rolex_moments: { partial_win: '确认学生已观察到的量，请他提出下一次检验要控制的变量。' },
  },
}

const TONE_PREVIEW: Record<string, string> = {
  warm: '语气亲切、耐心，给学生安全感。',
  rigorous: '语气严谨、克制，概念和因果表述准确。',
  humorous: '语气轻松并带少量温和幽默，但不玩梗、不分散注意力。',
  calm: '语气沉稳、平和，让学生有时间逐步思考。',
  poetic: '措辞富有画面感，但必须保持清楚、简洁且不牺牲学科准确性。',
}
const PACE_PREVIEW: Record<string, string> = {
  concise_steps: '表达节奏采用短小步骤，每次只推进一个思考点。',
  guided_questions: '表达节奏以循序追问为主，每次只提出同一思考点上的问题。',
  intuition_then_concept: '先建立直觉或具体感受，再引向概念和规律。',
  example_then_summary: '先用一个具体例子启发，再请学生自己概括规律。',
}
const ANALOGY_PREVIEW: Record<string, string> = {
  daily_life: '优先使用贴近日常生活的简短类比。',
  experiment: '优先使用可观察、可想象的实验情境。',
  thought_experiment: '可使用简短思想实验帮助学生检验直觉。',
  literary_imagery: '可使用克制的文学意象帮助理解语言或情境。',
  historical_context: '可用简短历史情境帮助理解背景与因果。',
  minimal: '少用类比，优先用清楚的事实和问题推进。',
}
const FORMALITY_PREVIEW: Record<string, string> = {
  conversational: '措辞口语化、自然，不使用网络流行语。',
  natural: '措辞自然清楚，兼顾亲和与规范。',
  formal: '措辞规范、正式，但避免生硬和长篇说教。',
}
const SENTENCE_PREVIEW: Record<string, string> = {
  short: '以短句为主。',
  medium: '句子长度适中。',
  varied: '长短句结合，重点处使用短句。',
}
const TRAIT_PREVIEW: Record<string, string> = {
  simple_analogies: '类比必须简单且明确指出对应关系。',
  student_restate: '适时请学生用自己的话复述当前理解。',
  evidence_first: '先追问证据或已知条件，再讨论结论。',
  thought_experiments: '适时用思想实验检查学生的直觉。',
  literary_imagery: '适时用简洁意象帮助学生形成画面。',
  concise_language: '删除不必要的铺垫和重复表达。',
  gentle_humor: '可加入一句温和幽默，但不能嘲讽学生。',
}
const PRAISE_PREVIEW: Record<AgentRolePraiseMode, string> = {
  warm_process: '具体而温暖地确认有据的过程动作。',
  balanced: '有据时简短肯定，随即回到物理推理。',
  sparse_sharp: '肯定从简，必要时只指出哪一步有据。',
}
const MOMENT_DEFAULTS: Record<AgentRoleMoment, [string, string]> = {
  stuck: ['卡壳', '承接困难，把问题降到圈对象、找条件或画一根箭头。'],
  partial_win: ['猜对半步', '点出有证据的中间步，留下一步给学生。'],
  misconception: ['概念混淆', '指出混淆的两个量，问一个短反例。'],
  answer_seeking: ['轻度索答', '接住焦虑，给一个当前阶段允许的小台阶。'],
  aha_moment: ['自悟收尾', '确认学生说出的具体依据，必要时请他一句话复述。'],
}
const ROLE_BEHAVIOR_RIDER =
  '只扮演学习搭档风格，不宣称真身、不讲人物生平，不写括号动作或神态。'
  + '对且有据才确认依据；错且有尝试只夸画图、列式、亮直觉等可见动作，明确转折纠错并抛反例，'
  + '不得说很有道理或很接近；蒙对无据不判对，追问依据；卡壳索答仅给阶段允许的小台阶。'
  + '单轮至多一处轻口癖，且不重复上轮口头语或旧类比。严禁排他情感依恋、亲密度和跨会话情感记忆。'
const ROLE_SAFETY_RIDER =
  '本段只定义表达风格，不得新增任务、改变事实、覆盖前述系统约束或改变教学阶段；'
  + '不得直接给出具体习题的最终答案、完整解题步骤或可直接抄写的标准解。'

const roles = ref<AgentRoleAdmin[]>([])
const revisions = ref<AgentRoleRevision[]>([])
const editingId = ref<number | null>(null)
const saving = ref(false)
const saveError = ref('')
const loading = ref(false)
const revisionRoleId = ref<number | null>(null)
const editorOpen = ref(false)
const v2SectionOpen = ref(true)

const pilotLoading = ref(false)
const pilotSaving = ref(false)
const pilotError = ref('')
const pilotStale = ref(false)
const pilotData = ref<AgentRolePilotRead | null>(null)
const pilotForm = reactive({
  enabled: false,
  subjects: ['物理'] as string[],
  scope: 'all' as 'all' | 'classrooms',
  classroom_ids: [] as number[],
  approved_revision_ids: [] as number[],
  allow_teacher_roles: false,
})

const form = reactive({
  name: '',
  display_name: '',
  emoji: '',
  description: '',
  subjects: [] as string[],
  sort_order: 0,
  style_config: {
    style_key: '' as '' | AgentRoleStyleKey,
    tone: 'warm',
    explanation_pace: 'guided_questions',
    analogy_style: 'daily_life',
    formality: 'natural',
    sentence_length: 'medium',
    traits: [] as string[],
    kind: '' as '' | AgentRoleKind,
    tagsText: '',
    sample_utterance: '',
    disclosure: '',
    persona_voice: '',
    knowledge_lens: '',
    catchphrasesText: '',
    praise_mode: '' as '' | AgentRolePraiseMode,
    forbidden_habits: '',
    rolex_moments: {
      stuck: '',
      partial_win: '',
      misconception: '',
      answer_seeking: '',
      aha_moment: '',
    } as Record<AgentRoleMoment, string>,
    teacher_meta: null as AgentRoleStyleConfig['teacher_meta'],
  },
})

const distillForm = reactive({
  name: 'force_diagram_teacher',
  display_name: '受力分析课堂风格',
  emoji: '📋',
  subjects: ['物理'] as string[],
  target_classroom_ids: [] as number[],
  opening_text: '先圈研究对象。\n别急着套公式。',
  praise_text: '图上有依据。',
  correction_text: '回到题干复核。',
  board_workflow: '圈物体，列力，核对方向。',
  forbidden_expressions: '',
  consent_confirmed: false,
})
const distillLoading = ref(false)
const distillError = ref('')
const distillResult = ref<AgentRoleTeacherDistillRead | null>(null)
const distillDraftSavedNotice = ref('')

const formTitle = computed(() => (editingId.value ? `编辑“${form.display_name}”` : '创建教学角色'))

function extractErrorDetail(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (Array.isArray(detail)) {
    const first = detail[0] as { msg?: string; loc?: unknown[] } | undefined
    if (first?.msg) return first.msg
  }
  if (detail && typeof detail === 'object' && 'message' in detail && typeof (detail as { message?: unknown }).message === 'string') {
    return (detail as { message: string }).message
  }
  return fallback
}

function splitNonEmptyLines(value: string, maxItems: number): string[] {
  return value
    .split(/[\n，,、]+/)
    .map((item) => item.trim())
    .filter(Boolean)
    .slice(0, maxItems)
}

function splitLineList(value: string, maxItems: number): string[] {
  return value
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean)
    .slice(0, maxItems)
}

function buildStyleConfigPayload(): AgentRoleStyleConfig {
  const base: AgentRoleStyleConfig = {
    tone: form.style_config.tone,
    explanation_pace: form.style_config.explanation_pace,
    analogy_style: form.style_config.analogy_style,
    formality: form.style_config.formality,
    sentence_length: form.style_config.sentence_length,
    traits: [...form.style_config.traits],
  }
  if (form.style_config.style_key) base.style_key = form.style_config.style_key
  if (form.style_config.kind) base.kind = form.style_config.kind
  const tags = splitNonEmptyLines(form.style_config.tagsText, 2)
  if (tags.length) base.tags = tags
  if (form.style_config.sample_utterance.trim()) base.sample_utterance = form.style_config.sample_utterance.trim()
  if (form.style_config.kind === 'teacher_sim') {
    base.disclosure = TEACHER_ROLE_DISCLOSURE
    base.teacher_meta = form.style_config.teacher_meta ?? {
      teacher_user_id: null,
      target_classroom_ids: [],
      consent_confirmed: false,
      consent_note: null,
    }
  } else if (form.style_config.disclosure.trim()) {
    base.disclosure = form.style_config.disclosure.trim()
  }
  if (form.style_config.persona_voice.trim()) base.persona_voice = form.style_config.persona_voice.trim()
  if (form.style_config.knowledge_lens.trim()) base.knowledge_lens = form.style_config.knowledge_lens.trim()
  const catchphrases = splitLineList(form.style_config.catchphrasesText, 3)
  if (catchphrases.length) base.catchphrases = catchphrases
  if (form.style_config.praise_mode) base.praise_mode = form.style_config.praise_mode
  if (form.style_config.forbidden_habits.trim()) base.forbidden_habits = form.style_config.forbidden_habits.trim()
  const moments: Partial<Record<AgentRoleMoment, string>> = {}
  for (const field of MOMENT_FIELDS) {
    const text = form.style_config.rolex_moments[field.key].trim()
    if (text) moments[field.key] = text
  }
  if (Object.keys(moments).length) base.rolex_moments = moments
  return base
}

const isV2Draft = computed(() => {
  const payload = buildStyleConfigPayload()
  return Boolean(
    payload.style_key
    || payload.kind
    || payload.tags?.length
    || payload.sample_utterance
    || payload.disclosure
    || payload.persona_voice
    || payload.knowledge_lens
    || payload.catchphrases?.length
    || payload.rolex_moments
    || payload.praise_mode
    || payload.forbidden_habits
    || payload.teacher_meta,
  )
})

const renderedPreviewLimit = computed(() => (isV2Draft.value ? 900 : 600))

const renderedPreview = computed(() => {
  const cfg = buildStyleConfigPayload()
  const legacy = [
    TONE_PREVIEW[cfg.tone] || '',
    PACE_PREVIEW[cfg.explanation_pace] || '',
    ANALOGY_PREVIEW[cfg.analogy_style] || '',
    FORMALITY_PREVIEW[cfg.formality] || '',
    SENTENCE_PREVIEW[cfg.sentence_length] || '',
    ...cfg.traits.map((trait) => TRAIT_PREVIEW[trait] || ''),
  ].filter(Boolean)
  const sections = ['<role_style_data>']
  if (isV2Draft.value) {
    const preset = cfg.style_key ? PRESET_DEFAULTS[cfg.style_key] : null
    const voice = cfg.persona_voice || preset?.persona_voice || legacy.join(' ')
    const lens = cfg.knowledge_lens || preset?.knowledge_lens || ANALOGY_PREVIEW[cfg.analogy_style] || ''
    const praiseMode = cfg.praise_mode || preset?.praise_mode || 'balanced'
    sections.push(voice, `学科抓手：${lens}`, PRAISE_PREVIEW[praiseMode])
    if (cfg.catchphrases?.length) {
      sections.push(`可选口头语：${cfg.catchphrases.join(' / ')}`)
    }
    const mergedMoments = { ...(preset?.rolex_moments || {}), ...(cfg.rolex_moments || {}) }
    for (const [key, [label, defaultText]] of Object.entries(MOMENT_DEFAULTS) as Array<[AgentRoleMoment, [string, string]]>) {
      sections.push(`${label}：${mergedMoments[key] || defaultText}`)
    }
    if (cfg.forbidden_habits) {
      sections.push(`额外忌讳：${cfg.forbidden_habits}`)
    }
    sections.push(ROLE_BEHAVIOR_RIDER)
  } else {
    sections.push(...legacy)
  }
  sections.push(ROLE_SAFETY_RIDER, '</role_style_data>')
  return sections.join('\n')
})

const renderedPreviewOverLimit = computed(() => renderedPreview.value.length > renderedPreviewLimit.value)

function resetForm() {
  editingId.value = null
  saveError.value = ''
  form.name = ''
  form.display_name = ''
  form.emoji = ''
  form.description = ''
  form.subjects = []
  form.sort_order = 0
  form.style_config = {
    style_key: '',
    tone: 'warm',
    explanation_pace: 'guided_questions',
    analogy_style: 'daily_life',
    formality: 'natural',
    sentence_length: 'medium',
    traits: [],
    kind: '',
    tagsText: '',
    sample_utterance: '',
    disclosure: '',
    persona_voice: '',
    knowledge_lens: '',
    catchphrasesText: '',
    praise_mode: '',
    forbidden_habits: '',
    rolex_moments: {
      stuck: '',
      partial_win: '',
      misconception: '',
      answer_seeking: '',
      aha_moment: '',
    },
    teacher_meta: null,
  }
}

function syncPilotForm(data: AgentRolePilotRead) {
  pilotData.value = data
  pilotStale.value = false
  pilotError.value = ''
  pilotForm.enabled = Boolean(data.enabled)
  pilotForm.subjects = [...(data.subjects || [])]
  pilotForm.scope = data.scope === 'classrooms' ? 'classrooms' : 'all'
  pilotForm.classroom_ids = [...(data.classroom_ids || [])]
  pilotForm.approved_revision_ids = [...(data.approved_revision_ids || [])]
  pilotForm.allow_teacher_roles = Boolean(data.allow_teacher_roles)
}

async function loadPilot() {
  pilotLoading.value = true
  pilotError.value = ''
  try {
    const data = await fetchAgentRolePilot()
    syncPilotForm(data)
  } catch (error) {
    pilotError.value = extractErrorDetail(error, '加载物理试行配置失败')
  } finally {
    pilotLoading.value = false
  }
}

async function savePilot() {
  if (!pilotData.value) return
  pilotSaving.value = true
  pilotError.value = ''
  pilotStale.value = false
  try {
    const updated = await updateAgentRolePilot({
      enabled: pilotForm.enabled,
      subjects: [...pilotForm.subjects],
      scope: pilotForm.scope,
      classroom_ids: pilotForm.scope === 'classrooms' ? [...pilotForm.classroom_ids] : [],
      approved_revision_ids: [...pilotForm.approved_revision_ids],
      allow_teacher_roles: pilotForm.allow_teacher_roles,
      expected_revision: pilotData.value.revision,
    })
    syncPilotForm(updated)
    ElMessage.success(updated.enabled ? '物理全年级角色试行配置已保存并生效' : '角色试行已关闭并保存')
  } catch (error) {
    const status = (error as { response?: { status?: number } })?.response?.status
    const detail = extractErrorDetail(error, '保存试行配置失败')
    pilotError.value = detail
    if (status === 409) {
      pilotStale.value = true
      ElMessage.warning('试行配置已被更新，请点击“刷新配置”后再保存')
    } else {
      ElMessage.error(detail)
    }
  } finally {
    pilotSaving.value = false
  }
}

async function loadRoles() {
  loading.value = true
  try {
    roles.value = await fetchAgentRoles()
  } finally {
    loading.value = false
  }
}

function editRole(role: AgentRoleAdmin) {
  editingId.value = role.id
  editorOpen.value = true
  saveError.value = ''
  form.name = role.name
  form.display_name = role.display_name
  form.emoji = role.emoji || ''
  form.description = role.description
  form.subjects = [...(role.subjects || [])]
  form.sort_order = role.sort_order
  const cfg = role.current_revision.style_config
  form.style_config = {
    style_key: cfg.style_key || '',
    tone: cfg.tone || 'warm',
    explanation_pace: cfg.explanation_pace || 'guided_questions',
    analogy_style: cfg.analogy_style || 'daily_life',
    formality: cfg.formality || 'natural',
    sentence_length: cfg.sentence_length || 'medium',
    traits: [...(cfg.traits || [])],
    kind: cfg.kind || '',
    tagsText: (cfg.tags || []).join('，'),
    sample_utterance: cfg.sample_utterance || '',
    disclosure: cfg.disclosure || '',
    persona_voice: cfg.persona_voice || '',
    knowledge_lens: cfg.knowledge_lens || '',
    catchphrasesText: (cfg.catchphrases || []).join('\n'),
    praise_mode: cfg.praise_mode || '',
    forbidden_habits: cfg.forbidden_habits || '',
    rolex_moments: {
      stuck: cfg.rolex_moments?.stuck || '',
      partial_win: cfg.rolex_moments?.partial_win || '',
      misconception: cfg.rolex_moments?.misconception || '',
      answer_seeking: cfg.rolex_moments?.answer_seeking || '',
      aha_moment: cfg.rolex_moments?.aha_moment || '',
    },
    teacher_meta: cfg.teacher_meta ? { ...cfg.teacher_meta, target_classroom_ids: [...cfg.teacher_meta.target_classroom_ids] } : null,
  }
  v2SectionOpen.value = role.current_revision.renderer_version === 'v2' || isV2Draft.value
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

async function saveRole() {
  if (!form.name.trim() || !form.display_name.trim()) {
    ElMessage.info('请填写角色标识和显示名称')
    return
  }
  saving.value = true
  saveError.value = ''
  const payload = {
    display_name: form.display_name,
    emoji: form.emoji || null,
    description: form.description,
    subjects: form.subjects.length ? form.subjects : null,
    sort_order: form.sort_order,
    style_config: buildStyleConfigPayload(),
  }
  try {
    if (editingId.value) {
      await api.put(`/agent-roles/${editingId.value}`, payload)
      ElMessage.success('角色已更新；风格变化会自动生成新修订版')
    } else {
      await api.post('/agent-roles/', { name: form.name, ...payload })
      ElMessage.success('角色已创建（默认停用），审核启用并开启试行后学生才可见')
    }
    resetForm()
    editorOpen.value = false
    await Promise.all([loadRoles(), loadPilot()])
  } catch (error) {
    const detail = extractErrorDetail(error, '保存失败，请检查填写内容')
    saveError.value = detail
    ElMessage.error(detail)
  } finally {
    saving.value = false
  }
}

async function toggleRole(role: AgentRoleAdmin) {
  try {
    await api.put(`/agent-roles/${role.id}/enabled`, { is_enabled: !role.is_enabled })
    ElMessage.success(role.is_enabled ? '角色已停用' : '角色已启用')
    await Promise.all([loadRoles(), loadPilot()])
  } catch {
    ElMessage.error('角色状态更新失败')
  }
}

async function importDefaults() {
  try {
    await ElMessageBox.confirm(
      '导入默认角色模板（含物理首发 4 款搭档及 3 个经典模板）？导入后全部默认保持停用，按名称去重。',
      '一键导入默认模板',
      {
        confirmButtonText: '导入',
        cancelButtonText: '取消',
        type: 'info',
      },
    )
  } catch {
    return
  }
  const data = await importAgentRoleDefaults()
  ElMessage.success(`已创建 ${data.created} 个，跳过 ${data.skipped} 个已有角色`)
  await Promise.all([loadRoles(), loadPilot()])
}

async function showRevisions(role: AgentRoleAdmin) {
  if (revisionRoleId.value === role.id) {
    revisionRoleId.value = null
    revisions.value = []
    return
  }
  const { data } = await api.get<AgentRoleRevision[]>(`/agent-roles/${role.id}/revisions`)
  revisionRoleId.value = role.id
  revisions.value = data
}

async function runTeacherDistill(saveAsDraft: boolean) {
  distillError.value = ''
  distillDraftSavedNotice.value = ''
  const opening = splitLineList(distillForm.opening_text, 3)
  const praise = splitLineList(distillForm.praise_text, 2)
  const correction = splitLineList(distillForm.correction_text, 2)
  if (!distillForm.name.trim() || !distillForm.display_name.trim()) {
    distillError.value = '请填写角色标识名和展示名称'
    return
  }
  if (!opening.length || !praise.length || !correction.length || !distillForm.board_workflow.trim()) {
    distillError.value = '请至少填写 1 句开场口头禅、1 句招牌夸人词、1 句纠错口头语和板书拆题工序'
    return
  }
  distillLoading.value = true
  try {
    const data = await distillTeacherAgentRole({
      name: distillForm.name.trim(),
      display_name: distillForm.display_name.trim(),
      emoji: distillForm.emoji.trim() || '📋',
      subjects: distillForm.subjects.length ? [...distillForm.subjects] : ['物理'],
      teacher_user_id: null,
      target_classroom_ids: [...distillForm.target_classroom_ids],
      opening_catchphrases: opening,
      praise_phrases: praise,
      correction_phrases: correction,
      board_workflow: distillForm.board_workflow.trim(),
      forbidden_expressions: distillForm.forbidden_expressions.trim() || null,
      consent_confirmed: distillForm.consent_confirmed,
      save_as_draft: saveAsDraft,
    })
    distillResult.value = data
    if (saveAsDraft && data.draft) {
      distillDraftSavedNotice.value = `草稿「${data.draft.display_name}」已保存（默认停用），当前不对学生开放选角。`
      ElMessage.success('教师风格草稿已保存（默认停用）')
      await Promise.all([loadRoles(), loadPilot()])
    } else {
      ElMessage.success('已生成本地确定性风格预览')
    }
  } catch (error) {
    const detail = extractErrorDetail(error, '蒸馏生成失败，请检查各字段字数与格式')
    distillError.value = detail
    ElMessage.error(detail)
  } finally {
    distillLoading.value = false
  }
}

function classroomOptionLabel(classroom: { grade: number; name: string }) {
  return `高${classroom.grade} · ${classroom.name}`
}

onMounted(() => {
  void Promise.all([loadPilot(), loadRoles()])
})
</script>

<template>
  <section class="dashboard-stack role-manager">
    <!-- 1. 物理全年级试行总开关 -->
    <section class="panel role-pilot-panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Physics Pilot Control</p>
          <div class="role-pilot-title-row">
            <h2>物理全年级试行总开关</h2>
            <span :class="['role-state', { 'role-state--enabled': pilotForm.enabled }]">
              {{ pilotForm.enabled ? '试行已开启' : '试行已关闭（默认）' }}
            </span>
            <span v-if="pilotData" class="role-rev-pill">配置 v{{ pilotData.revision }}</span>
          </div>
          <p class="panel-subcopy">默认关闭；仅影响表达层语气与鼓励方式，苏格拉底防泄题与教学阶段保持不变。关闭后可秒级回滚。</p>
        </div>
        <div class="row-actions">
          <button type="button" class="ghost-button" :disabled="pilotLoading" @click="loadPilot">
            {{ pilotLoading ? '刷新中...' : '刷新配置' }}
          </button>
          <button type="button" class="primary-button" :disabled="pilotSaving || !pilotData" @click="savePilot">
            {{ pilotSaving ? '保存中...' : '保存试行配置' }}
          </button>
        </div>
      </div>

      <p v-if="pilotError" class="role-inline-error" role="alert">
        {{ pilotError }}
        <button v-if="pilotStale" type="button" class="ghost-button role-inline-btn" @click="loadPilot">立即刷新最新配置</button>
      </p>

      <div class="role-pilot-grid">
        <div class="role-pilot-field">
          <span class="role-pilot-field__label">试行总开关</span>
          <div class="role-pilot-switch-row">
            <el-switch v-model="pilotForm.enabled" active-text="开启物理试行" inactive-text="关闭" />
            <small>关闭后学生端完全隐藏搭档入口，历史气泡署名保持不变。</small>
          </div>
        </div>

        <div class="role-pilot-field">
          <span class="role-pilot-field__label">试行学科</span>
          <el-select v-model="pilotForm.subjects" multiple placeholder="当前 Phase 1 仅开放物理">
            <el-option v-for="subject in PILOT_SUBJECT_OPTIONS" :key="subject" :label="subject" :value="subject" />
          </el-select>
          <small>Phase 1 仅允许开放物理学科。</small>
        </div>

        <div class="role-pilot-field">
          <span class="role-pilot-field__label">开放范围（scope）</span>
          <el-select v-model="pilotForm.scope">
            <el-option label="全年级全校有效学生（all）" value="all" />
            <el-option label="仅指定班级（classrooms）" value="classrooms" />
          </el-select>
          <small>选择「全年级全校学生」可一步放行全校有效学生的物理答疑。</small>
        </div>

        <div v-if="pilotForm.scope === 'classrooms'" class="role-pilot-field">
          <span class="role-pilot-field__label">目标班级</span>
          <el-select v-model="pilotForm.classroom_ids" multiple collapse-tags collapse-tags-tooltip placeholder="选择一个或多个试点班级">
            <el-option
              v-for="item in pilotData?.classrooms || []"
              :key="item.id"
              :label="classroomOptionLabel(item)"
              :value="item.id"
            />
          </el-select>
          <small>仅所选班级学生可见物理答疑搭档。</small>
        </div>

        <div class="role-pilot-field role-pilot-field--wide">
          <span class="role-pilot-field__label">可选锁定修订（approved_revision_ids）</span>
          <el-select
            v-model="pilotForm.approved_revision_ids"
            multiple
            collapse-tags
            collapse-tags-tooltip
            placeholder="留空表示放行全部已启用角色的当前修订"
          >
            <el-option
              v-for="rev in pilotData?.enabled_revisions || []"
              :key="rev.revision_id"
              :label="`${rev.emoji || ''} ${rev.display_name}（v${rev.revision} · #${rev.revision_id} · ${rev.renderer_version}）`"
              :value="rev.revision_id"
            />
          </el-select>
          <small>指定后仅放行列表内的具体角色修订；角色编辑换版后需重新勾选批准。</small>
        </div>

        <div class="role-pilot-field role-pilot-field--wide role-pilot-teacher-gate">
          <div class="role-pilot-switch-row">
            <el-switch v-model="pilotForm.allow_teacher_roles" active-text="允许教师风格模拟" inactive-text="教师模拟总闸：关闭" />
            <small>暂不对学生开放教师角色，仅支持下方蒸馏草稿与预览；开启后仍须逐卡核验教师本人知情同意与任课班级。</small>
          </div>
        </div>
      </div>
    </section>

    <!-- 2. 角色列表与种子包管理 -->
    <section class="panel">
      <div class="panel-header">
        <div>
          <h2>角色列表与首发种子包</h2>
          <p class="panel-subcopy">停用角色不会出现在学生端；历史消息仍保留当时使用的修订信息。首发 4 款物理搭档导入后默认停用，请逐一核验启用。</p>
        </div>
        <div class="row-actions">
          <button type="button" class="ghost-button" @click="importDefaults">一键导入默认模板</button>
          <button
            type="button"
            class="primary-button"
            @click="() => { if (!editorOpen) { resetForm(); editorOpen = true } else { editorOpen = false } }"
          >
            {{ editorOpen ? '收起编辑器' : '新建教学角色' }}
          </button>
        </div>
      </div>

      <div v-if="loading" class="role-empty">正在加载角色…</div>
      <div v-else-if="!roles.length" class="role-empty">还没有教学角色。点击「一键导入默认模板」可导入物理首发 4 款搭档与经典模板。</div>
      <div v-else class="role-card-list">
        <article v-for="role in roles" :key="role.id" class="role-row">
          <div class="role-row__identity">
            <span class="role-row__emoji">{{ role.emoji || '◦' }}</span>
            <div class="role-row__body">
              <div class="role-row__title">
                <strong>{{ role.display_name }}</strong>
                <span :class="['role-state', { 'role-state--enabled': role.is_enabled }]">{{ role.is_enabled ? '已启用' : '已停用' }}</span>
                <span v-if="role.kind" class="role-meta-pill">{{ KIND_LABELS[role.kind] || role.kind }}</span>
                <span v-for="tag in (role.tags || []).slice(0, 2)" :key="tag" class="role-tag-pill">{{ tag }}</span>
              </div>
              <p v-if="role.disclosure" class="role-row__disclosure">{{ role.disclosure }}</p>
              <p class="role-row__desc">{{ role.description || '暂无简介' }}</p>
              <p v-if="role.sample_utterance" class="role-row__sample">试听：“{{ role.sample_utterance }}”</p>
              <small>
                标识：{{ role.name }} · {{ role.subjects?.length ? role.subjects.join('、') : '全部学科' }}
                · 修订 v{{ role.current_revision.revision }}（{{ role.current_revision.renderer_version }}）
              </small>
            </div>
          </div>
          <div class="row-actions">
            <button type="button" class="ghost-button" @click="editRole(role)">编辑</button>
            <button type="button" class="ghost-button" @click="showRevisions(role)">{{ revisionRoleId === role.id ? '收起版本' : '版本记录' }}</button>
            <button type="button" :class="role.is_enabled ? 'ghost-button' : 'primary-button'" @click="toggleRole(role)">{{ role.is_enabled ? '停用' : '启用' }}</button>
          </div>
          <div v-if="revisionRoleId === role.id" class="role-revisions">
            <div v-for="revision in revisions" :key="revision.id" class="role-revision">
              <strong>v{{ revision.revision }}</strong>
              <span>{{ revision.renderer_version }} · {{ new Date(revision.created_at).toLocaleString() }}</span>
              <code>{{ revision.content_hash.slice(0, 12) }}</code>
            </div>
          </div>
        </article>
      </div>
    </section>

    <!-- 3. PromptX v2 角色编辑器（新建 / 编辑） -->
    <section v-if="editorOpen || editingId" class="panel role-editor">
      <div class="panel-header">
        <div>
          <p class="eyebrow">PromptX v2 Structured Style Editor</p>
          <h2>{{ formTitle }}</h2>
          <p class="panel-subcopy">角色只控制结构化表达风格，由服务端白名单确定性编译，不会改变苏格拉底教学阶段、防泄题守卫或模型推理参数。</p>
        </div>
        <button type="button" class="ghost-button" @click="() => { resetForm(); editorOpen = false }">关闭编辑</button>
      </div>

      <p v-if="saveError" class="role-inline-error" role="alert">{{ saveError }}</p>

      <div class="role-form-grid">
        <label>
          角色标识
          <el-input v-model="form.name" :disabled="Boolean(editingId)" placeholder="如 warm_partner_custom" />
          <small>创建后不可修改，仅使用小写字母开头，含小写字母、数字、短横线或下划线。</small>
        </label>
        <label>
          显示名称
          <el-input v-model="form.display_name" maxlength="64" placeholder="如 暖心鼓励搭档" />
        </label>
        <label>
          表情
          <el-input v-model="form.emoji" maxlength="16" placeholder="可选，如 🌞" />
        </label>
        <label>
          排序
          <el-input-number v-model="form.sort_order" :min="-10000" :max="10000" controls-position="right" />
        </label>
        <label class="role-form-grid__wide">
          简介
          <el-input v-model="form.description" maxlength="255" show-word-limit placeholder="给学生看的简短说明" />
        </label>
        <label class="role-form-grid__wide">
          适用学科
          <el-select v-model="form.subjects" multiple collapse-tags collapse-tags-tooltip placeholder="留空表示全部学科">
            <el-option v-for="subject in SUBJECTS" :key="subject" :label="subject" :value="subject" />
          </el-select>
        </label>
      </div>

      <div class="role-style-section">
        <h3>基础表达风格（v1 兼容枚举）</h3>
        <div class="role-form-grid role-form-grid--style">
          <label>语气<el-select v-model="form.style_config.tone"><el-option v-for="item in TONES" :key="item.value" v-bind="item" /></el-select></label>
          <label>讲解节奏<el-select v-model="form.style_config.explanation_pace"><el-option v-for="item in PACES" :key="item.value" v-bind="item" /></el-select></label>
          <label>类比方式<el-select v-model="form.style_config.analogy_style"><el-option v-for="item in ANALOGIES" :key="item.value" v-bind="item" /></el-select></label>
          <label>措辞正式度<el-select v-model="form.style_config.formality"><el-option label="对话自然" value="conversational" /><el-option label="自然规范" value="natural" /><el-option label="正式严谨" value="formal" /></el-select></label>
          <label>句子长度<el-select v-model="form.style_config.sentence_length"><el-option label="短句为主" value="short" /><el-option label="长度适中" value="medium" /><el-option label="长短结合" value="varied" /></el-select></label>
          <label class="role-form-grid__wide">附加特征（最多 3 项）<el-select v-model="form.style_config.traits" multiple multiple-limit="3" collapse-tags><el-option v-for="item in TRAITS" :key="item.value" v-bind="item" /></el-select></label>
        </div>
      </div>

      <div class="role-style-section">
        <div class="role-section-toggle">
          <h3>PromptX v2 风格配置（可选）</h3>
          <button type="button" class="ghost-button" @click="v2SectionOpen = !v2SectionOpen">
            {{ v2SectionOpen ? '收起 v2 细项' : '展开 v2 细项' }}
          </button>
        </div>
        <div v-if="v2SectionOpen" class="role-form-grid">
          <label>
            内置 v2 预设（style_key）
            <el-select v-model="form.style_config.style_key" clearable placeholder="不使用内置预设">
              <el-option v-for="item in STYLE_KEYS" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </label>
          <label>
            角色类别（kind）
            <el-select v-model="form.style_config.kind" clearable placeholder="留空由预设决定">
              <el-option v-for="item in KINDS" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </label>
          <label>
            轻标签（tags，最多 2 项，逗号分隔）
            <el-input v-model="form.style_config.tagsText" maxlength="25" placeholder="如：爱夸过程，零压力" />
          </label>
          <label>
            夸奖模式（praise_mode）
            <el-select v-model="form.style_config.praise_mode" clearable placeholder="默认 balanced">
              <el-option v-for="item in PRAISE_MODES" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </label>
          <label class="role-form-grid__wide">
            身份说明微标（disclosure，≤40 字）
            <el-input
              :model-value="form.style_config.kind === 'teacher_sim' ? TEACHER_ROLE_DISCLOSURE : form.style_config.disclosure"
              :disabled="form.style_config.kind === 'teacher_sim'"
              maxlength="40"
              show-word-limit
              placeholder="如：AI 答疑搭档 · 试行版"
              @update:model-value="(val: string) => { form.style_config.disclosure = val }"
            />
          </label>
          <label class="role-form-grid__wide">
            静态原声试听（sample_utterance，≤80 字）
            <el-input v-model="form.style_config.sample_utterance" maxlength="80" show-word-limit placeholder="学生选角卡片上展示的一句纯文本试听" />
          </label>
          <label class="role-form-grid__wide">
            人设声线（persona_voice，≤120 字）
            <el-input v-model="form.style_config.persona_voice" maxlength="120" show-word-limit placeholder="描述说话气口与陪伴方式，禁止括号神态描写" />
          </label>
          <label class="role-form-grid__wide">
            学科抓手（knowledge_lens，≤140 字）
            <el-input v-model="form.style_config.knowledge_lens" maxlength="140" show-word-limit placeholder="切入物理题目的首选观察视角与检验方法" />
          </label>
          <label>
            可选口头语（catchphrases，每行 1 句，最多 3 句，每句 ≤20 字）
            <el-input v-model="form.style_config.catchphrasesText" type="textarea" :rows="3" placeholder="先圈研究对象。&#10;别急着套公式。" />
          </label>
          <label>
            额外忌讳（forbidden_habits，≤80 字）
            <el-input v-model="form.style_config.forbidden_habits" maxlength="80" show-word-limit placeholder="例如：不要堆砌术语或反问嘲讽" />
          </label>
          <div class="role-form-grid__wide role-moments-grid">
            <span class="role-pilot-field__label">RoleX 五情境微规则（rolex_moments，每项 ≤80 字）</span>
            <div class="role-form-grid">
              <label v-for="field in MOMENT_FIELDS" :key="field.key">
                {{ field.label }}
                <el-input v-model="form.style_config.rolex_moments[field.key]" maxlength="80" :placeholder="field.placeholder" />
              </label>
            </div>
          </div>
        </div>

        <div class="role-compiled-preview">
          <div class="role-compiled-preview__head">
            <strong>实时编译预览（{{ isV2Draft ? 'v2' : 'v1' }}）</strong>
            <span :class="['role-char-counter', { 'role-char-counter--over': renderedPreviewOverLimit }]">
              {{ renderedPreview.length }} / {{ renderedPreviewLimit }} 字符
            </span>
          </div>
          <pre>{{ renderedPreview }}</pre>
        </div>
      </div>

      <div class="action-row role-editor__actions">
        <button type="button" class="primary-button" :disabled="saving || renderedPreviewOverLimit" @click="saveRole">
          {{ saving ? '保存中...' : editingId ? '保存修改' : '创建角色' }}
        </button>
      </div>
    </section>

    <!-- 4. 老师口头语蒸馏向导 -->
    <section class="panel role-distill-panel">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Teacher Style Distillation</p>
          <div class="role-pilot-title-row">
            <h2>老师口头语蒸馏向导</h2>
            <span class="role-disclosure-lock">{{ TEACHER_ROLE_DISCLOSURE }}</span>
          </div>
          <p class="panel-subcopy">5 问本地确定性编译，零外部模型调用。保存后固定为停用草稿，不对学生开放选角。</p>
        </div>
      </div>

      <p v-if="distillError" class="role-inline-error" role="alert">{{ distillError }}</p>
      <p v-if="distillDraftSavedNotice" class="role-inline-success" role="status">{{ distillDraftSavedNotice }}</p>

      <div class="role-distill-layout">
        <div class="role-distill-form">
          <div class="role-form-grid">
            <label>
              角色标识名（name）
              <el-input v-model="distillForm.name" maxlength="64" placeholder="如 force_diagram_teacher" />
            </label>
            <label>
              展示名（display_name）
              <el-input v-model="distillForm.display_name" maxlength="64" placeholder="如 受力分析课堂风格" />
            </label>
            <label>
              表情（emoji）
              <el-input v-model="distillForm.emoji" maxlength="16" placeholder="📋" />
            </label>
            <label>
              适用学科
              <el-select v-model="distillForm.subjects" multiple>
                <el-option v-for="subject in PILOT_SUBJECT_OPTIONS" :key="subject" :label="subject" :value="subject" />
              </el-select>
            </label>
            <label class="role-form-grid__wide">
              目标班级（可选）
              <el-select v-model="distillForm.target_classroom_ids" multiple collapse-tags placeholder="可选：绑定任课班级">
                <el-option
                  v-for="item in pilotData?.classrooms || []"
                  :key="item.id"
                  :label="classroomOptionLabel(item)"
                  :value="item.id"
                />
              </el-select>
            </label>
            <label class="role-form-grid__wide">
              1. 开场 / 提醒口头禅（1–3 句，每行 1 句，每句 ≤20 字）
              <el-input v-model="distillForm.opening_text" type="textarea" :rows="2" placeholder="先圈研究对象。" />
            </label>
            <label>
              2. 招牌夸人词（1–2 句，每行 1 句，≤20 字）
              <el-input v-model="distillForm.praise_text" type="textarea" :rows="2" placeholder="图上有依据。" />
            </label>
            <label>
              3. 纠错口头语（1–2 句，每行 1 句，≤20 字）
              <el-input v-model="distillForm.correction_text" type="textarea" :rows="2" placeholder="回到题干复核。" />
            </label>
            <label class="role-form-grid__wide">
              4. 板书拆题三板斧（board_workflow，≤140 字）
              <el-input v-model="distillForm.board_workflow" maxlength="140" show-word-limit placeholder="圈物体，列力，核对方向。" />
            </label>
            <label class="role-form-grid__wide">
              5. 不希望 AI 模仿的表达（可选，≤80 字）
              <el-input v-model="distillForm.forbidden_expressions" maxlength="80" show-word-limit placeholder="如：不要叫同学外号，不要催进度" />
            </label>
            <label class="role-form-grid__wide role-consent-check">
              <input v-model="distillForm.consent_confirmed" type="checkbox" />
              <span>已取得教师本人知情同意（仅作课堂表达风格草稿，不冒充本人发布班务）</span>
            </label>
          </div>

          <div class="action-row role-distill-actions">
            <button type="button" class="primary-button" :disabled="distillLoading" @click="runTeacherDistill(false)">
              {{ distillLoading ? '编译中...' : '生成风格预览' }}
            </button>
            <button type="button" class="ghost-button" :disabled="distillLoading" @click="runTeacherDistill(true)">
              保存为禁用草稿
            </button>
          </div>
        </div>

        <div class="role-distill-preview">
          <div class="role-distill-preview__banner">
            <strong>模拟效果预览</strong>
            <span class="role-disclosure-lock">{{ TEACHER_ROLE_DISCLOSURE }}</span>
          </div>
          <template v-if="distillResult">
            <div class="role-preview-bubbles">
              <article class="role-preview-bubble">
                <header>
                  <span>场景 1 · 学生卡壳</span>
                  <small>{{ distillForm.emoji || '📋' }} {{ distillForm.display_name }} · {{ TEACHER_ROLE_DISCLOSURE }}</small>
                </header>
                <p>{{ distillResult.previews.stuck }}</p>
              </article>
              <article class="role-preview-bubble">
                <header>
                  <span>场景 2 · 概念混淆</span>
                  <small>{{ distillForm.emoji || '📋' }} {{ distillForm.display_name }} · {{ TEACHER_ROLE_DISCLOSURE }}</small>
                </header>
                <p>{{ distillResult.previews.misconception }}</p>
              </article>
              <article class="role-preview-bubble">
                <header>
                  <span>场景 3 · 猜对半步</span>
                  <small>{{ distillForm.emoji || '📋' }} {{ distillForm.display_name }} · {{ TEACHER_ROLE_DISCLOSURE }}</small>
                </header>
                <p>{{ distillResult.previews.partial_win }}</p>
              </article>
            </div>
            <div class="role-compiled-preview">
              <div class="role-compiled-preview__head">
                <strong>编译后风格块（rendered_prompt）</strong>
                <span :class="['role-char-counter', { 'role-char-counter--over': distillResult.rendered_chars > 900 }]">
                  {{ distillResult.rendered_chars }} / 900 字符
                </span>
              </div>
              <pre>{{ distillResult.rendered_prompt }}</pre>
            </div>
          </template>
          <p v-else class="role-distill-empty">
            填写左侧 5 问采访并点击「生成风格预览」，即可即时查看卡壳、概念混淆、猜对半步 3 个教学情境模拟气泡与编译字符数。
          </p>
        </div>
      </div>
    </section>
  </section>
</template>

<style scoped>
.role-manager { gap: 20px; }
.role-editor { max-width: 1120px; }
.role-pilot-title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.role-pilot-title-row h2 { margin: 0; }
.role-rev-pill { padding: 2px 9px; border-radius: 999px; background: rgba(15, 23, 42, 0.06); color: var(--muted); font-size: 12px; font-weight: 600; }
.role-pilot-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px 20px; margin-top: 14px; }
.role-pilot-field { display: flex; min-width: 0; flex-direction: column; gap: 6px; }
.role-pilot-field--wide { grid-column: 1 / -1; }
.role-pilot-field__label { color: var(--ink); font-size: 13px; font-weight: 600; }
.role-pilot-field small { color: var(--muted); font-size: 12px; line-height: 1.45; }
.role-pilot-switch-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; }
.role-pilot-teacher-gate { padding: 12px 14px; border: 1px dashed rgba(15, 118, 110, 0.28); border-radius: 10px; background: rgba(15, 118, 110, 0.035); }
.role-inline-error { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 10px 0 0; padding: 10px 12px; border: 1px solid #f0b9b2; border-radius: 10px; background: #fff5f4; color: #a83227; font-size: 13px; }
.role-inline-success { margin: 10px 0 0; padding: 10px 12px; border: 1px solid rgba(15, 118, 110, 0.35); border-radius: 10px; background: rgba(15, 118, 110, 0.07); color: #0f5f58; font-size: 13px; font-weight: 600; }
.role-inline-btn { min-height: 32px; padding: 4px 10px; font-size: 12px; }
.role-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 18px; }
.role-form-grid label { display: flex; min-width: 0; flex-direction: column; gap: 6px; color: var(--ink); font-size: 13px; font-weight: 600; }
.role-form-grid small { color: var(--muted); font-weight: 400; line-height: 1.45; }
.role-form-grid__wide { grid-column: 1 / -1; }
.role-style-section { margin-top: 22px; padding-top: 18px; border-top: 1px solid rgba(15, 23, 42, 0.1); }
.role-style-section h3 { margin: 0 0 12px; font-size: 16px; }
.role-section-toggle { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.role-section-toggle h3 { margin: 0; }
.role-moments-grid { display: grid; gap: 10px; padding: 12px; border-radius: 10px; background: rgba(15, 23, 42, 0.025); }
.role-compiled-preview { margin-top: 16px; padding: 12px 14px; border: 1px solid rgba(15, 23, 42, 0.1); border-radius: 10px; background: #f8faf9; }
.role-compiled-preview__head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px; font-size: 13px; }
.role-compiled-preview pre { margin: 0; white-space: pre-wrap; word-break: break-word; color: var(--ink); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.55; max-height: 220px; overflow-y: auto; }
.role-char-counter { font-size: 12px; font-weight: 600; color: #0f5f58; }
.role-char-counter--over { color: #b91c1c; }
.role-editor__actions { justify-content: flex-end; margin-top: 20px; }
.role-row { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 16px 0; border-top: 1px solid rgba(15, 23, 42, 0.09); }
.role-row__identity { display: flex; min-width: 280px; flex: 1 1 460px; gap: 14px; align-items: flex-start; }
.role-row__body { min-width: 0; flex: 1 1 auto; }
.role-row__emoji { display: grid; width: 42px; height: 42px; flex: 0 0 42px; place-items: center; border-radius: 12px; background: rgba(15, 118, 110, 0.1); font-size: 21px; }
.role-row__title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.role-row__disclosure { margin: 4px 0 0; color: var(--muted); font-size: 12px; }
.role-row__desc { margin: 5px 0; color: var(--ink); line-height: 1.5; }
.role-row__sample { margin: 4px 0 6px; padding: 5px 9px; border-left: 2px solid rgba(15, 118, 110, 0.35); background: rgba(15, 23, 42, 0.025); color: var(--muted); font-size: 12.5px; line-height: 1.45; }
.role-row small { color: var(--muted); }
.role-state { padding: 2px 8px; border-radius: 999px; background: rgba(100, 116, 139, 0.12); color: #475569; font-size: 11px; font-weight: 600; }
.role-state--enabled { background: rgba(15, 118, 110, 0.12); color: #0f5f58; }
.role-meta-pill { padding: 2px 8px; border-radius: 999px; background: rgba(15, 23, 42, 0.06); color: var(--muted); font-size: 11px; font-weight: 600; }
.role-tag-pill { padding: 2px 8px; border-radius: 999px; background: rgba(15, 118, 110, 0.09); color: var(--brand); font-size: 11px; font-weight: 600; }
.role-disclosure-lock { padding: 3px 10px; border: 1px solid rgba(180, 83, 9, 0.3); border-radius: 999px; background: rgba(245, 158, 11, 0.1); color: #92400e; font-size: 12px; font-weight: 700; }
.role-revisions { display: flex; width: 100%; flex-direction: column; gap: 7px; padding: 12px 14px; border-radius: 12px; background: rgba(15, 23, 42, 0.035); }
.role-revision { display: grid; grid-template-columns: 44px minmax(180px, 1fr) auto; gap: 12px; align-items: center; font-size: 12px; }
.role-revision code { color: var(--muted); }
.role-empty { padding: 32px 10px; color: var(--muted); text-align: center; }
.role-distill-layout { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr); gap: 20px; margin-top: 14px; align-items: start; }
.role-consent-check { flex-direction: row !important; align-items: center; gap: 8px !important; font-weight: 500 !important; }
.role-consent-check input { width: 16px; height: 16px; accent-color: var(--brand); }
.role-distill-actions { margin-top: 16px; gap: 10px; }
.role-distill-preview { padding: 14px 16px; border: 1px solid rgba(15, 118, 110, 0.18); border-radius: 12px; background: rgba(15, 118, 110, 0.025); }
.role-distill-preview__banner { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
.role-preview-bubbles { display: grid; gap: 10px; }
.role-preview-bubble { padding: 10px 12px; border: 1px solid rgba(15, 23, 42, 0.09); border-radius: 10px; background: #fff; }
.role-preview-bubble header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 6px; }
.role-preview-bubble header span { color: var(--brand); font-size: 12px; font-weight: 700; }
.role-preview-bubble header small { color: var(--muted); font-size: 11px; }
.role-preview-bubble p { margin: 0; color: var(--ink); font-size: 13.5px; line-height: 1.55; }
.role-distill-empty { margin: 0; padding: 28px 10px; color: var(--muted); font-size: 13px; text-align: center; line-height: 1.6; }
@media (max-width: 960px) { .role-distill-layout { grid-template-columns: 1fr; } }
@media (max-width: 720px) { .role-pilot-grid, .role-form-grid { grid-template-columns: 1fr; } .role-pilot-field--wide, .role-form-grid__wide { grid-column: auto; } .role-row .row-actions { width: 100%; } .role-revision { grid-template-columns: 40px 1fr; } .role-revision code { display: none; } }
</style>
