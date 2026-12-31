<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'

import { confirmDialog, toastError, toastSuccess } from '../utils/notify'

import { rememberConversation, recalledConversation } from '../utils/chatSession'

import PhysicsLinks from '../components/PhysicsLinks.vue'
import { link, contextETag, leaveEntry, initialChat, restorePosition, returnLink } from '../utils/integration'
import { observeHints } from '../utils/hintVisibility'
import FormulaEditor from '../components/FormulaEditor.vue'
import GitHubRepoText from '../components/GitHubRepoText.vue'
import { readFormulaSelection, type FormulaSelection } from '../utils/formulaEditor'

import { useAuthorizedAssets } from '../composables/useAuthorizedAssets'
import { useAuthStore } from '../stores/auth'
import {
  api,
  ChatGenerationInProgressError,
  StreamResponseError,
  type AgentRolePublic,
  type ChatModelOption,
  type ChatModelStatus,
  type ChatSubjectOption,
  type ChatConversationRead,
  type ChatMessageAttachment,
  type ChatMessageRead,
  fetchActiveNotifications,
  fetchChatModelStatuses,
  fetchChatModels,
  fetchChatSubjects,
  fetchIncentiveSummary,
  fetchQuestionRecommendations,
  streamChat,
  type KnowledgeAsset,
  type IncentiveGrant,
  type IncentiveSummary,
  type NotificationItem,
  type QuestionRecommendation,
} from '../utils/api'
import { StreamSmoother } from '../utils/streamSmoothing'
import { forceLoginRedirect } from '../utils/navigation'
import {
  createCroppedImageFile,
  createRotatedImageBlob,
  defaultCropRect,
  moveCropRect,
  previewRectToNaturalRect,
  resizeCropRect,
  scaleCropRect,
  type CropHandle,
  type CropRect,
  type CropRotation,
  type ImageSize,
} from '../utils/imageCrop'
import {
  CHAT_IMAGE_TOO_LARGE_MESSAGE,
  HEIC_EXPORT_MESSAGE,
  INVALID_IMAGE_MESSAGE,
  MAX_CHAT_IMAGE_BYTES,
  MAX_CHAT_IMAGE_LONG_EDGE,
  prepareChatImageUpload,
} from '../utils/chatImageUpload'
import { collectInlineAssetIds, renderMaterialText, renderRichText, type InlineRichTextAsset } from '../utils/richText'
import { OPEN_QUICK_GUIDE_KEY } from '../utils/quickGuide'

interface ConversationSummary {
  id: number
  subject: string
  topic: string
  guidance_stage: string
  resolved: boolean
  is_archived: boolean
  is_pinned: boolean
  last_message_at?: string | null
}

type RecommendationMode = 'context' | 'keyword'

const SHOW_RECOMMENDATION_PANEL = false
const RECOMMENDATION_FETCH_LIMIT = 3
const RECOMMENDATION_PAGE_SIZE = 3
const recommendationDifficultyOptions = [
  { value: 'basic', label: '简单优先' },
  { value: 'standard', label: '标准题' },
  { value: 'advanced', label: '更难题' },
] as const
const GUIDANCE_STAGE_LABELS: Record<string, string> = {
  initial_guidance: '先梳理题意',
  scaffold_hint: '正在搭起解题思路',
  fallback_walkthrough: '等你完成最后一步',
}
const DEFAULT_CHAT_MODELS: ChatModelOption[] = [
  { key: 'glm-5.3-flash-chat', name: 'GLM-5.3-Flash', description: '高中答疑' },
]
const CHAT_DRAFT_STORAGE_PREFIX = 'studyagent-student-chat-draft:v1'
const CHAT_DRAFT_POINTER_PREFIX = 'studyagent-student-chat-active-draft:v1'
const SAFE_IMAGE_ERROR_MESSAGES = new Set([
  '只支持上传 1 张图片',
  CHAT_IMAGE_TOO_LARGE_MESSAGE,
  HEIC_EXPORT_MESSAGE,
  INVALID_IMAGE_MESSAGE,
  '当前浏览器不支持图片裁剪',
  '图片裁剪失败，请重试',
])
const resourceTypeOptions = [
  { value: 'knowledge_note', label: '知识讲义' },
  { value: 'textbook', label: '教材' },
  { value: 'exercise', label: '习题例题' },
  { value: 'question_set', label: '题库试卷' },
  { value: 'extension', label: '拓展资料' },
]
const difficultyOptions = [
  { value: 'basic', label: '基础' },
  { value: 'standard', label: '标准' },
  { value: 'advanced', label: '提高' },
  { value: 'challenge', label: '挑战' },
]
const IMAGE_ONLY_PLACEHOLDER = '[图片提问]'
const MODEL_STATUS_REFRESH_MS = 300000
const form = reactive({
  subject: '物理',
  message: '',
  deepReasoning: false,
  roleId: null as number | null,
})
const conversations = ref<ConversationSummary[]>([])
const showArchived = ref(false)
const archivingConversationIds = ref<Set<number>>(new Set())
const visibleConversations = computed(() => conversations.value.filter((item) => item.is_archived === showArchived.value))
const messages = ref<ChatMessageRead[]>([])
const material = ref<any>(null)
const pictures = ref<string[]>([])
const contextUnavailable = ref(false)
let reading = 0
let stopObserving: (() => void) | undefined
const scrollPosition = () => chatStreamRef.value?.scrollTop || 0

function resetMaterial() {
  reading++
  stopObserving?.()
  stopObserving = undefined
  material.value = null
  contextUnavailable.value = false
  contextETag.value = ''
  pictures.value.forEach(url=>URL.revokeObjectURL(url))
  pictures.value = []
}

async function loadMaterial(id: number) {
  const turn = reading
  contextUnavailable.value = true
  try {
    const prefix = 'conversations/' + id
    const {data, headers} = await link(prefix + '/context')
    if (turn !== reading) return
    const etag = headers.get('ETag')
    if (!etag) return
    contextETag.value = etag
    for (const asset of data.context.images || []) {
      const result = await link(prefix + '/images/' + asset.asset_id)
      if (turn !== reading) return
      if (result.headers.get("ETag") !== etag) throw new Error("题图已更新")
      pictures.value.push(URL.createObjectURL(result.data))
    }
    material.value = data.context
    contextUnavailable.value = false
    await nextTick()
    if (turn === reading && data.context.kind === 'question' && chatStreamRef.value && authStore.user) {
      stopObserving = observeHints(authStore.user.id,chatStreamRef.value)
    }
  } catch { /* Leave this context closed. Ordinary conversations are still available. */ }
}

function returnToSource() {
  if (returnLink.value) window.location.replace(returnLink.value)
}

function freezeChat() {
  streamAbortController?.abort()
  activeReplyController?.abort()
}

function recheckMaterial() {
  const id = currentConversationId.value
  if (id && (material.value || contextUnavailable.value)) {
    resetMaterial()
    void loadMaterial(id)
  }
}
const latestMessage = computed(() => messages.value[messages.value.length - 1])
const notifications = ref<NotificationItem[]>([])
const incentiveSummary = ref<IncentiveSummary>({
  total_points: 0,
  level: 1,
  next_level_points: null,
  current_streak_days: 0,
  longest_streak_days: 0,
  badges: [],
  counters: {},
  has_unread_praise: false,
})
const growthProgress = computed(() => {
  const inc = incentiveSummary.value
  // 积分进度：next_level_points 为「升到下一级所需总积分」，满级时给满环
  const pointsPct = inc.next_level_points != null && inc.next_level_points > 0
    ? Math.min(1, Math.max(0, inc.total_points / inc.next_level_points))
    : 1
  // 等级进度：按 10 级一个周期的环内进度（封顶 1）
  const levelPct = Math.min(1, ((inc.level - 1) % 10) / 10 + 0.1)
  // 连续学习进度：相对个人最长纪录（无历史时满环）
  const streakPct = inc.longest_streak_days > 0
    ? Math.min(1, inc.current_streak_days / inc.longest_streak_days)
    : 1
  return { points: pointsPct, level: levelPct, streak: streakPct }
})

function ringDashOffset(pct: number): string {
  const c = 2 * Math.PI * 19
  return String(c * (1 - Math.min(1, Math.max(0, pct))))
}

const currentConversationId = ref<number | null>(null)
const sending = ref(false)
const stopping = ref(false)
const activeReplyDialog = ref(false)
const activeReplyConflict = ref<{ requestId: string; resend: () => Promise<void> } | null>(null)
const activeReply = reactive({
  content: '',
  assets: [] as KnowledgeAsset[],
  error: '',
  viewing: false,
  finished: false,
  stopping: false,
})
let activeReplyController: AbortController | null = null
const historyOpen = ref(false)
const noticesOpen = ref(false)
const subjectPickerOpen = ref(false)
const sessionMenuOpen = ref(false)
const composerFocused = ref(false)
const composerRef = ref<HTMLElement | null>(null)
const formulaEditorRef = ref<InstanceType<typeof FormulaEditor> | null>(null)
const COMPOSER_TA_MAX = 180

const composerCentered = computed(() => !messages.value.length && !material.value && !contextUnavailable.value)

function autoGrowComposerInput(): void {
  const ta = messageInputRef.value
  if (!ta) return
  const baseMin = composerFocused.value ? 66 : 44
  ta.style.height = 'auto'
  ta.style.height = `${Math.min(Math.max(ta.scrollHeight, baseMin), COMPOSER_TA_MAX)}px`
}

function handleComposerFocus(): void {
  composerFocused.value = true
  handleMessageInputFocus()
  void nextTick(autoGrowComposerInput)
}

function handleComposerBlur(): void {
  composerFocused.value = false
  void nextTick(autoGrowComposerInput)
}

function openFormulaEditor(): void {
  formulaEditorRef.value?.openEditor()
}
const attachmentSheetOpen = ref(false)
const chatBanDialogVisible = ref(false)
const chatBanDialogMessage = ref('')
const router = useRouter()
defineExpose({
  openHistory: () => { historyOpen.value = true },
  newQuestion: () => { if (!sending.value && !resolveSubmitting.value) startNewConversation() },
  openNotices: () => { noticesOpen.value = true },
})
const settingsOpen = ref(false)
const resolveDialogVisible = ref(false)
const resolveSubmitting = ref(false)
const resolveReflection = ref('')
const currentConversationResolved = ref(false)
const pinningConversationIds = ref<Set<number>>(new Set())
const deletingConversationIds = ref<Set<number>>(new Set())
const guidanceStage = ref('initial_guidance')
const recommendationPool = ref<QuestionRecommendation[]>([])
const recommendationOffset = ref(0)
const recommendationSeed = ref('')
const recommendationSeedMode = ref<RecommendationMode | ''>('')
const recommendationLoading = ref(false)
const recommendationError = ref('')
const recommendationDifficulty = ref<'basic' | 'standard' | 'advanced'>('basic')
const recommendationMode = ref<RecommendationMode>('context')
const recommendationKeyword = ref('')
const chatStreamRef = ref<HTMLElement | null>(null)
const followLatest = ref(true)
const previewAttachment = ref<ChatMessageAttachment | null>(null)
const imagePreviewVisible = ref(false)
const imagePreviewUrl = ref('')
const imagePreviewError = ref('')
const imagePreviewZoom = ref(1)
const messageInputRef = ref<HTMLTextAreaElement | null>(null)
const composerComposing = ref(false)
const cameraInputRef = ref<HTMLInputElement | null>(null)
const galleryInputRef = ref<HTMLInputElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const cropImageRef = ref<HTMLImageElement | null>(null)
const cropStageRef = ref<HTMLElement | null>(null)
const pendingImageFile = ref<File | null>(null)
const pendingImagePreviewUrl = ref('')
const draftImageMessageId = ref<number | null>(null)
const draftImageStatus = ref<'loading' | 'missing' | null>(null)
let draftImageLoad = 0
const cropDialogVisible = ref(false)
const cropSourceFile = ref<File | null>(null)
const cropSourceUrl = ref('')
const cropRotatedUrl = ref('')
const cropRotation = ref<CropRotation>(0)
const cropImageReady = ref(false)
const cropRotating = ref(false)
const cropSelection = reactive<CropRect>({ x: 0, y: 0, width: 1, height: 1 })
const cropStageSize = reactive<ImageSize>({ width: 0, height: 0 })
const cropNaturalSize = reactive<ImageSize>({ width: 0, height: 0 })
const cropDragging = ref(false)
const cropApplying = ref(false)
const cropDisplayUrl = computed(() => cropRotatedUrl.value || cropSourceUrl.value)
const cropNaturalDimensions = computed(() => {
  if (!cropImageReady.value || cropStageSize.width <= 0 || cropNaturalSize.width <= 0) {
    return null
  }
  return previewRectToNaturalRect(
    { ...cropSelection },
    { width: cropStageSize.width, height: cropStageSize.height },
    { width: cropNaturalSize.width, height: cropNaturalSize.height },
  )
})
const CROP_HANDLES: ReadonlyArray<{ id: CropHandle; label: string }> = [
  { id: 'nw', label: '拖动左上角调整裁剪区域' },
  { id: 'n', label: '拖动上边缘调整裁剪区域' },
  { id: 'ne', label: '拖动右上角调整裁剪区域' },
  { id: 'e', label: '拖动右边缘调整裁剪区域' },
  { id: 'se', label: '拖动右下角调整裁剪区域' },
  { id: 's', label: '拖动下边缘调整裁剪区域' },
  { id: 'sw', label: '拖动左下角调整裁剪区域' },
  { id: 'w', label: '拖动左边缘调整裁剪区域' },
]
const previousSubject = ref(form.subject)
const chatSubjects = ref<ChatSubjectOption[]>([])
const chatSubjectsLoading = ref(false)
const chatSubjectsError = ref(false)
const chatModels = ref<ChatModelOption[]>(DEFAULT_CHAT_MODELS)
const modelPickerOpen = ref(false)
const attachmentActions = computed(() => {
  const actions: { name: string; key: string; color?: string }[] = [
    { name: '拍照上传', key: 'camera' },
    { name: '从文件选择', key: 'file' },
    { name: '从相册选择', key: 'gallery' },
  ]
  if (pendingImageFile.value) actions.push({ name: '裁剪当前题图', key: 'crop' })
  return actions
})
function pickAttachmentAction(action: { key: string }) {
  attachmentSheetOpen.value = false
  if (action.key === 'camera') triggerCameraCapture()
  else if (action.key === 'file') fileInputRef.value?.click()
  else if (action.key === 'gallery') triggerGalleryPicker()
  else if (action.key === 'crop' && pendingImageFile.value) openCropDialog(pendingImageFile.value)
}
const chosenModel = shallowRef<ChatModelOption | null>(null)
const modelCatalogLoaded = ref(false)
let modelCatalogRequest = 0
const agentRoles = ref<AgentRolePublic[]>([])
const chatModelStatuses = ref<Record<string, ChatModelStatus>>({})
const modelStatusLoading = ref(false)
const screenReaderAnnouncement = ref('')
const activeDraftStorageKey = ref('')
let hydratingDraft = false
let streamAbortController: AbortController | null = null
let modelStatusTimer: ReturnType<typeof window.setInterval> | null = null
let cropPointerStart: {
  pointerId: number
  mode: 'draw' | 'move' | 'resize'
  handle?: CropHandle
  x: number
  y: number
  initial: CropRect
} | null = null
let cropRotateToken = 0
let cropResizeObserver: ResizeObserver | null = null
const localAttachmentUrls = new Set<string>()
const { assetUrl, assetFailed, markAssetFailed, openAsset, preloadAssets, ensureAssetUrl } = useAuthorizedAssets()
const authStore = useAuthStore()
const openQuickGuide = inject(OPEN_QUICK_GUIDE_KEY, null)
const accountPath = computed(() => authStore.user?.role === 'teacher' ? '/teacher' : '/student')

const MAX_ACTIVE_CONVERSATIONS = 10
const CONVERSATION_LIMIT_MESSAGE = `未归档对话已达上限 ${MAX_ACTIVE_CONVERSATIONS} 个，请先归档或删除一个旧对话`
const sessionTitle = computed(() => conversations.value.find((item) => item.id === currentConversationId.value)?.topic || '把问题一步步想清楚')
const currentConversation = computed(() => (
  conversations.value.find((item) => item.id === currentConversationId.value) || null
))
const currentConversationArchived = computed(() => Boolean(currentConversation.value?.is_archived))
const activeConversationCount = computed(() => conversations.value.filter((item) => !item.is_archived).length)
const activeConversationLimitReached = computed(() => activeConversationCount.value >= MAX_ACTIVE_CONVERSATIONS)
// 名额满时不替学生自动归档，直接提示由学生自己挑一个旧对话归档或删除；服务端同样校验并返回 409。
const composerLocked = computed(() => (
  !selectedSubject.value
  || contextUnavailable.value
  || currentConversationArchived.value
  || currentConversationResolved.value
  || (!currentConversationId.value && activeConversationLimitReached.value)
))
const composerLockMessage = computed(() => {
  if (subjectUnavailableMessage.value) return subjectUnavailableMessage.value
  if (currentConversationArchived.value) return '归档对话仅可查看，请先恢复为未归档对话。'
  if (currentConversationResolved.value) return '已解决对话仅可查看，请先从“更多”中恢复为继续思考。'
  if (!currentConversationId.value && activeConversationLimitReached.value) return `${CONVERSATION_LIMIT_MESSAGE}，再新建。`
  return ''
})

function rememberCurrentConversation(id: number | null) {
  const student = authStore.user?.id
  if (student != null) rememberConversation(window.localStorage, student, id)
}

async function restoreLastConversation(): Promise<boolean> {
  const student = authStore.user?.id
  if (student == null) return false
  const id = recalledConversation(window.localStorage, student)
  if (!id) return false
  const known = conversations.value.find((item) => item.id === id)
  if (known?.is_archived) {
    rememberCurrentConversation(null)
    return false
  }
  const restored = await openConversation(id)
  if (restored) toast('已回到上次的问题，可以继续追问。', 'info')
  return restored
}

async function syncSentAttachment(conversationId: number, index: number, message: ChatMessageRead) {
  try {
    const { data } = await api.get<ChatConversationRead>(`/chat/history/${conversationId}`)
    const saved = data.messages[index]
    if (currentConversationId.value !== conversationId || messages.value[index] !== message
      || saved?.role !== 'user' || saved.content !== message.content || !saved.attachment) return
    await ensureAssetUrl(saved.attachment)
    const oldUrl = message.attachment?.url
    message.attachment = saved.attachment
    revokeLocalAttachmentUrl(oldUrl)
  } catch { /* The local preview stays usable; history can retry the persistent attachment. */ }
}

async function retryMessageAttachment(attachment: ChatMessageAttachment) {
  try { await ensureAssetUrl(attachment) } catch { toastError('图片暂时无法加载，请检查网络后重试。') }
}

const visibleRecommendations = computed(() => (
  recommendationPool.value.slice(recommendationOffset.value, recommendationOffset.value + RECOMMENDATION_PAGE_SIZE)
))

const defaultModel = computed(() => chatModels.value[0])
const selectedModel = computed(() => chosenModel.value
  ? chatModels.value.find(item => item.key === chosenModel.value?.key) ?? chosenModel.value
  : defaultModel.value)
const canUseDeepReasoning = computed(() => Boolean(selectedModel.value?.supports_deep_reasoning))
const selectedModelProblem = computed(() => modelProblem(selectedModel.value, !!chosenModel.value))
const selectedModelQuota = computed(() => modelQuotaLabel(selectedModel.value))
const selectedSubject = computed(() => chatSubjects.value.find((item) => item.name === form.subject))
const subjectUnavailableMessage = computed(() => {
  if (chatSubjectsError.value) return '学科列表暂时无法加载，请重试。'
  if (chatSubjectsLoading.value && !chatSubjects.value.length) return '正在加载学科…'
  if (!chatSubjects.value.length) return '管理员暂未启用答疑学科。'
  if (!selectedSubject.value) {
    return currentConversationId.value
      ? `${form.subject}已停用，可以回看记录。选择已启用学科可新建对话。`
      : '请选择已启用的学科。'
  }
  return ''
})
const studentMessageCount = computed(() => messages.value.filter((item) => (
  item.role === 'user' && (item.delivery_status || 'completed') === 'completed'
)).length)
const showCompletionAction = computed(() => Boolean(
  currentConversationId.value
  && (currentConversationResolved.value || studentMessageCount.value >= 2),
))
const sessionStageLabel = computed(() => (
  currentConversationResolved.value ? '已完成本次思考' : stageLabel(guidanceStage.value)
))
const resolveReflectionLength = computed(() => resolveReflection.value.trim().length)
const canSkipReflection = computed(() => resolveReflectionLength.value === 0)
const canSubmitReflection = computed(() => (
  resolveReflectionLength.value >= 20 && resolveReflectionLength.value <= 500
))
const resolveReflectionHint = computed(() => {
  if (resolveReflectionLength.value === 0) {
    return '可以直接跳过；如果写下关键思路，请至少填写 20 字。'
  }
  if (resolveReflectionLength.value < 20) {
    return `还差 ${20 - resolveReflectionLength.value} 字，或清空后选择跳过反思。`
  }
  return '这段总结会帮助你以后回看自己的思路。'
})
const canSend = computed(() => (
  Boolean(form.message.trim() || pendingImageFile.value)
  && !sending.value
  && !draftImageStatus.value
  && canSendToSelectedModel.value
))
interface SubmittedDraft {
  requestId: string
  conversationId: number | null
  text: string
  imageMessageId: number | null
  userMessageId?: number
  resendAllowed?: boolean
}
const submittedDraft = shallowRef<SubmittedDraft | null>(null)
const retryMessageId = ref<number | null>(null)
const latestFailedQuestion = computed(() => {
  const last = latestMessage.value
  const question = last?.role === 'assistant' && last.error ? messages.value[messages.value.length - 2] : last
  return question?.role === 'user' && question.delivery_status === 'failed' ? question : null
})
const matchesSubmittedDraft = computed(() => {
  const draft = submittedDraft.value
  if (draft && activeDraftStorageKey.value === buildDraftStorageKey()) {
    return draft.resendAllowed !== true && draft.text === form.message.trim() && draft.imageMessageId === draftImageMessageId.value
      && Boolean(pendingImageFile.value) === (draft.imageMessageId !== null)
  }
  // An older image draft can still point to a submitted turn, even after newer messages.
  const imageMessageId = draftImageMessageId.value
  const question = imageMessageId
    ? messages.value.find(item => item.role === 'user' && item.id === imageMessageId)
    : latestFailedQuestion.value
  return Boolean(question && (question.content === IMAGE_ONLY_PLACEHOLDER ? '' : question.content) === form.message.trim()
    && Boolean(question.attachment) === Boolean(pendingImageFile.value)
    && (!question.attachment || draftImageMessageId.value === question.id))
})
const canRetryQuestion = computed(() => Boolean(
  submittedDraft.value && retryMessageId.value && latestFailedQuestion.value?.id === retryMessageId.value
  && canSend.value && matchesSubmittedDraft.value,
))
const canSendToSelectedModel = computed(() => (
  !composerLocked.value
  && !selectedModelProblem.value
))
const hasRecommendations = computed(() => visibleRecommendations.value.length > 0)
const canRequestRecommendations = computed(() => {
  if (!selectedSubject.value) return false
  if (recommendationMode.value === 'keyword') {
    return recommendationKeyword.value.trim().length >= 2
  }
  return Boolean(currentConversationId.value && getLastUserMessage())
})

function subjectCapabilityLabel(subject: ChatSubjectOption | null): string {
  if (subject?.question_bank_available) {
    return '校本资料与题库可用'
  }
  if (subject?.knowledge_base_available) {
    return '校本资料可用'
  }
  return '通用答疑'
}

function draftStorageAvailable(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.sessionStorage !== 'undefined'
  } catch {
    return false
  }
}

function readDraftStorageValue(storageKey: string): string {
  if (!storageKey || !draftStorageAvailable()) {
    return ''
  }
  try {
    return window.sessionStorage.getItem(storageKey) || ''
  } catch {
    return ''
  }
}

function writeDraftStorageValue(storageKey: string, value: string): boolean {
  if (!storageKey || !draftStorageAvailable()) {
    return false
  }
  try {
    window.sessionStorage.setItem(storageKey, value)
    return true
  } catch {
    return false
  }
}

function removeDraftStorageValue(storageKey: string) {
  if (!storageKey || !draftStorageAvailable()) {
    return
  }
  try {
    window.sessionStorage.removeItem(storageKey)
  } catch {
    // Storage may be unavailable in a restricted WebView; drafting must still work in memory.
  }
}

function buildDraftStorageKey(
  subject = form.subject,
  conversationId: number | null = currentConversationId.value,
): string {
  const studentKey = authStore.user?.id ?? authStore.user?.username ?? 'student'
  const conversationKey = conversationId ? `conversation-${conversationId}` : 'new'
  return `${CHAT_DRAFT_STORAGE_PREFIX}:${studentKey}:${subject}:${conversationKey}`
}

function buildDraftPointerKey(): string {
  const studentKey = authStore.user?.id ?? authStore.user?.username ?? 'student'
  return `${CHAT_DRAFT_POINTER_PREFIX}:${studentKey}`
}

function readDraftPointer(): {
  storage_key: string
  subject: string
  conversation_id: number | null
} | null {
  if (!draftStorageAvailable()) {
    return null
  }
  try {
    const raw = readDraftStorageValue(buildDraftPointerKey())
    if (!raw) {
      return null
    }
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (typeof parsed.storage_key !== 'string' || typeof parsed.subject !== 'string') {
      removeDraftStorageValue(buildDraftPointerKey())
      return null
    }
    return {
      storage_key: parsed.storage_key,
      subject: parsed.subject,
      conversation_id: typeof parsed.conversation_id === 'number' ? parsed.conversation_id : null,
    }
  } catch {
    removeDraftStorageValue(buildDraftPointerKey())
    return null
  }
}

function writeDraftPointer(storageKey: string) {
  if (!draftStorageAvailable()) {
    return
  }
  writeDraftStorageValue(buildDraftPointerKey(), JSON.stringify({
    storage_key: storageKey,
    subject: form.subject,
    conversation_id: currentConversationId.value,
  }))
}

function removeDraft(storageKey: string) {
  if (!storageKey || !draftStorageAvailable()) {
    return
  }
  removeDraftStorageValue(storageKey)
  removeDraftStorageValue(`${storageKey}:image`)
  removeDraftStorageValue(`${storageKey}:submission`)
  if (readDraftPointer()?.storage_key === storageKey) {
    removeDraftStorageValue(buildDraftPointerKey())
  }
}

function persistDraft(value: string) {
  if (hydratingDraft || !draftStorageAvailable()) {
    return
  }
  const storageKey = activeDraftStorageKey.value || buildDraftStorageKey()
  activeDraftStorageKey.value = storageKey
  if (value.trim()) {
    if (writeDraftStorageValue(storageKey, value)) {
      writeDraftPointer(storageKey)
    }
  } else if (readDraftStorageValue(`${storageKey}:image`)) {
    removeDraftStorageValue(storageKey)
    writeDraftPointer(storageKey)
  } else {
    removeDraft(storageKey)
  }
}

function setDraftInput(value: string) {
  hydratingDraft = true
  form.message = value
  hydratingDraft = false
}

function loadDraftForCurrentContext() {
  const storageKey = buildDraftStorageKey()
  activeDraftStorageKey.value = storageKey
  const storedDraft = readDraftStorageValue(storageKey)
  setDraftInput(storedDraft)
  if (storedDraft.trim() || readDraftStorageValue(`${storageKey}:image`)) {
    writeDraftPointer(storageKey)
  }
  restoreDraftSubmission(storageKey)
}

function restoreDraftSubmission(storageKey: string) {
  retryMessageId.value = null
  let draft: SubmittedDraft | null = null
  try {
    const stored = JSON.parse(readDraftStorageValue(`${storageKey}:submission`) || 'null')
    if (typeof stored?.requestId === 'string' && stored.requestId.length > 0
      && stored.requestId.length <= 64 && typeof stored.text === 'string'
      && (stored.imageMessageId === null || (Number.isInteger(stored.imageMessageId) && stored.imageMessageId >= 0))) {
      draft = stored
    }
  } catch { /* Older or invalid storage. */ }
  submittedDraft.value = draft
  void restoreDraftImage(storageKey).then(async () => {
    if (!draft?.requestId || submittedDraft.value !== draft || !matchesSubmittedDraft.value
      || !draft.conversationId || draft.conversationId !== currentConversationId.value
      || storageKey !== buildDraftStorageKey()) return
    try {
      const { data } = await api.post<{ user_message_id: number }>(
        `/chat/requests/${encodeURIComponent(draft.requestId)}/retry-check`,
        { conversation_id: draft.conversationId, message: draft.text, image_message_id: draft.imageMessageId },
      )
      if (submittedDraft.value === draft && storageKey === buildDraftStorageKey()) {
        retryMessageId.value = data.user_message_id
      }
    } catch { /* Keep the original draft and require an edit for a new question. */ }
  })
}

function rememberDraftSubmission(storageKey: string, pending: PendingChat, resendAllowed = false) {
  const draft = {
    requestId: pending.requestId,
    conversationId: pending.conversationId,
    text: pending.message,
    imageMessageId: pending.hadImage ? pending.userMessageId ?? 0 : null,
    userMessageId: pending.userMessageId,
    resendAllowed,
  }
  retryMessageId.value = null
  submittedDraft.value = draft
  writeDraftStorageValue(`${storageKey}:submission`, JSON.stringify(draft))
}

function rememberDraftImage(storageKey: string, messageId?: number) {
  if (writeDraftStorageValue(`${storageKey}:image`, String(messageId ?? 0))) {
    writeDraftPointer(storageKey)
  }
}

async function restoreDraftImage(storageKey: string) {
  resetPendingImage()
  const savedImage = readDraftStorageValue(`${storageKey}:image`)
  if (!savedImage) return
  draftImageStatus.value = 'missing'
  const attachment = currentConversationId.value
    ? messages.value.find(item => item.role === 'user' && item.id === Number(savedImage))?.attachment
    : null
  const attachmentId = attachment?.url.match(/^\/api\/chat\/attachments\/(\d+)$/)?.[1]
  if (!attachment || !attachmentId) return

  const load = draftImageLoad
  const isCurrent = () => load === draftImageLoad && storageKey === buildDraftStorageKey()
  draftImageStatus.value = 'loading'
  try {
    const { data } = await api.get<Blob>(`/chat/attachments/${attachmentId}`, { responseType: 'blob' })
    if (!isCurrent()) return
    if (!data.size || !data.type.startsWith('image/')) {
      draftImageStatus.value = 'missing'
      return
    }
    updatePendingImage(new File([data], attachment.filename, { type: data.type }), false, Number(savedImage))
  } catch {
    if (isCurrent()) draftImageStatus.value = 'missing'
  }
}

async function restoreLatestDraftContext(): Promise<boolean> {
  const pointer = readDraftPointer()
  if (!pointer || !draftStorageAvailable()) {
    return false
  }
  const draft = readDraftStorageValue(pointer.storage_key)
  const hasImage = Boolean(readDraftStorageValue(`${pointer.storage_key}:image`))
  const submission = readDraftStorageValue(`${pointer.storage_key}:submission`)
  if (!draft.trim() && !hasImage) {
    removeDraft(pointer.storage_key)
    return false
  }
  if (pointer.conversation_id && conversations.value.some((item) => item.id === pointer.conversation_id)) {
    return openConversation(pointer.conversation_id)
  }

  const subject = chatSubjects.value.some((item) => item.name === pointer.subject) ? pointer.subject : form.subject
  currentConversationId.value = null
  form.subject = subject
  previousSubject.value = subject
  const nextStorageKey = buildDraftStorageKey()
  if (pointer.storage_key !== nextStorageKey) {
    removeDraft(pointer.storage_key)
    if (draft) writeDraftStorageValue(nextStorageKey, draft)
    if (hasImage) rememberDraftImage(nextStorageKey)
    if (submission) writeDraftStorageValue(`${nextStorageKey}:submission`, submission)
  }
  activeDraftStorageKey.value = nextStorageKey
  setDraftInput(draft)
  writeDraftPointer(nextStorageKey)
  restoreDraftSubmission(nextStorageKey)
  return true
}

function clearSubmittedDraft(storageKey: string) {
  submittedDraft.value = null
  retryMessageId.value = null
  removeDraft(storageKey)
  activeDraftStorageKey.value = buildDraftStorageKey()
  removeDraft(activeDraftStorageKey.value)
  setDraftInput('')
  resetPendingImage()
}

function restoreSubmittedDraft(storageKey: string, value: string, hadImage = false, messageId?: number) {
  const currentStorageKey = buildDraftStorageKey()
  if (storageKey !== currentStorageKey) {
    removeDraft(storageKey)
  }
  activeDraftStorageKey.value = currentStorageKey
  setDraftInput(value)
  if (hadImage) rememberDraftImage(currentStorageKey, messageId)
  persistDraft(value)
}

function requestStatus(error: unknown): number | null {
  const status = (
    error as {
      status?: unknown
      response?: { status?: unknown }
    }
  )?.status ?? (error as { response?: { status?: unknown } })?.response?.status
  return typeof status === 'number' ? status : null
}

function requestErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message.trim() : ''
}

function isOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false
}

function safeImageFailureMessage(error: unknown, fallback: string): string {
  const message = requestErrorMessage(error)
  return SAFE_IMAGE_ERROR_MESSAGES.has(message) ? message : fallback
}

watch(() => form.message, (value) => {
  persistDraft(value)
  void nextTick(autoGrowComposerInput)
}, { flush: 'sync' })

let lastStreamClientHeight = 0

function syncFollowLatestOnResize() {
  const el = chatStreamRef.value
  if (!el) {
    return
  }
  const nextHeight = el.clientHeight
  if (nextHeight <= 0) {
    return
  }
  const heightChanged = lastStreamClientHeight > 0 && nextHeight !== lastStreamClientHeight
  lastStreamClientHeight = nextHeight
  if (heightChanged && followLatest.value) {
    scrollToBottom()
    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(() => {
        if (followLatest.value) scrollToBottom()
      })
    }
  }
}

watch(chatStreamRef, (el, _, onCleanup) => {
  if (!el) {
    lastStreamClientHeight = 0
    return
  }
  lastStreamClientHeight = el.clientHeight
  const onResize = () => syncFollowLatestOnResize()
  const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null
  observer?.observe(el)
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', onResize)
    window.visualViewport?.addEventListener('resize', onResize)
  }
  onCleanup(() => {
    observer?.disconnect()
    if (typeof window !== 'undefined') {
      window.removeEventListener('resize', onResize)
      window.visualViewport?.removeEventListener('resize', onResize)
    }
  })
}, { immediate: true })

function handleChatScroll() {
  const el = chatStreamRef.value
  if (!el) {
    return
  }
  if (lastStreamClientHeight > 0 && el.clientHeight !== lastStreamClientHeight) {
    syncFollowLatestOnResize()
    return
  }
  lastStreamClientHeight = el.clientHeight
  followLatest.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

function returnToLatest() {
  followLatest.value = true
  returnToLatestSmooth()
}

/* 回到底部：平滑滚动（与流式跟随的瞬时定位区分开，长对话不闪跳） */
function returnToLatestSmooth() {
  chatStreamRef.value?.scrollTo({ top: chatStreamRef.value.scrollHeight, behavior: 'smooth' })
}

function scrollToBottom() {
  if (!chatStreamRef.value) {
    return
  }
  chatStreamRef.value.scrollTop = chatStreamRef.value.scrollHeight
}

function queueScrollToBottom() {
  void nextTick(() => {
    if (followLatest.value) scrollToBottom()
  })
}

function handleMessageInputFocus() {
  window.setTimeout(() => {
    if (followLatest.value) scrollToBottom()
  }, 300)
}

function getComposerSelection() {
  const input = messageInputRef.value
  if (input?.value === form.message) return readFormulaSelection(input)
}

async function restoreComposerSelection(selection: FormulaSelection) {
  const draftKey = buildDraftStorageKey()
  await nextTick()
  const input = messageInputRef.value
  if (!input || input.disabled || input.value !== form.message || draftKey !== buildDraftStorageKey()) return
  input.setSelectionRange(selection.selectionStart, selection.selectionEnd, selection.selectionDirection)
  input.focus({ preventScroll: true })
}

async function loadConversations() {
  const { data } = await api.get<ConversationSummary[]>('/chat/history', { params: { include_archived: true, summary: true } })
  conversations.value = data
  if (currentConversationId.value) {
    currentConversationResolved.value = Boolean(
      data.find((item) => item.id === currentConversationId.value)?.resolved,
    )
  }
}

async function loadNotifications() {
  try {
    notifications.value = await fetchActiveNotifications()
  } catch (error) {
    console.error(error)
    notifications.value = []
  }
}

async function loadChatSubjects({ initial = false } = {}) {
  if (chatSubjectsLoading.value) return
  chatSubjectsLoading.value = true
  try {
    chatSubjects.value = await fetchChatSubjects()
    chatSubjectsError.value = false
    if ((initial || !form.subject) && !selectedSubject.value) {
      form.subject = chatSubjects.value[0]?.name ?? ''
      previousSubject.value = form.subject
    }
  } catch (error) {
    console.error(error)
    chatSubjects.value = []
    chatSubjectsError.value = true
  } finally {
    chatSubjectsLoading.value = false
  }
}

function refreshSubjectsOnFocus() {
  if (document.visibilityState === 'visible') void loadChatSubjects()
}

async function loadChatModels() {
  const request = ++modelCatalogRequest
  try {
    const models = await fetchChatModels()
    if (request !== modelCatalogRequest) return
    chatModels.value = models
    modelCatalogLoaded.value = true
  } catch {
    if (request !== modelCatalogRequest) return
    chatModels.value = chatModels.value.map(model => ({ ...model, quota: undefined }))
  }
}

function openModelPicker() {
  modelPickerOpen.value = true
  void loadChatModels()
  void refreshChatModelStatuses()
}

/* 弹层开关由 vant Popover reference 点击自动切换（v-model:show）；
   这里只负责在打开瞬间懒加载数据，避免与 vant 内部 toggle 打架 */
watch(modelPickerOpen, (open) => {
  if (open) {
    void loadChatModels()
    void refreshChatModelStatuses()
  }
})

function modelChoiceStorageKey() {
  return `studyagent:chat-model:${authStore.user?.id ?? 'student'}`
}

function restoreChatModelChoice() {
  try {
    const saved = JSON.parse(readDraftStorageValue(modelChoiceStorageKey()) || 'null')
    if (typeof saved?.key === 'string' && typeof saved.name === 'string') {
      chosenModel.value = { key: saved.key, name: saved.name, description: '' }
    }
  } catch { /* An invalid session value leaves the default route selected. */ }
}

function chooseChatModel(model: ChatModelOption | null) {
  if (sending.value || (model && modelProblem(model, true))) return
  if (selectedModel.value?.key !== (model ?? defaultModel.value)?.key) form.deepReasoning = false
  chosenModel.value = model
  if (model) {
    writeDraftStorageValue(modelChoiceStorageKey(), JSON.stringify({ key: model.key, name: model.name }))
  } else {
    removeDraftStorageValue(modelChoiceStorageKey())
  }
  modelPickerOpen.value = false
}

const MODEL_UNAVAILABLE = '模型暂不可用'
const MODEL_QUOTA_EXHAUSTED = '今日额度已用完'

function modelProblem(model?: ChatModelOption, explicit = false): string {
  if (!model) return modelCatalogLoaded.value ? MODEL_UNAVAILABLE : ''
  if (modelCatalogLoaded.value && !chatModels.value.some(item => item.key === model.key)) return MODEL_UNAVAILABLE
  if (model.quota?.quota_exhausted) return MODEL_QUOTA_EXHAUSTED
  const status = chatModelStatuses.value[model.key]
  const availability = explicit ? status?.explicit_status ?? status?.status : status?.status
  return availability === 'unavailable' ? MODEL_UNAVAILABLE : ''
}

function modelQuotaLabel(model?: ChatModelOption): string {
  const quota = chatModels.value.find(item => item.key === model?.key)?.quota
  if (!quota) return '今日额度未知'
  if (model?.billing_mode === 'free_local') return '今日额度不限'
  const tokens = model?.billing_mode === 'token_usage'
  const unit = tokens ? 'Token' : '次'
  const limit = tokens ? quota.daily_token_limit : quota.daily_request_limit
  const remaining = tokens ? quota.remaining_tokens : quota.remaining_requests
  if (typeof limit === 'number' && typeof remaining === 'number') {
    return `今日剩余 ${remaining.toLocaleString('zh-CN')} / ${limit.toLocaleString('zh-CN')} ${unit}`
  }
  if (limit == null && (quota.message === '不限次数' || quota.message === '不限 tokens')) {
    return `今日不限${tokens ? ' Token' : '次数'}`
  }
  return '今日额度未知'
}

async function loadAgentRoles(subject = form.subject) {
  if (!subject) {
    agentRoles.value = []
    return
  }
  try {
    const { data } = await api.get<AgentRolePublic[]>('/agent-roles/enabled', { params: { subject } })
    agentRoles.value = data
    if (form.roleId !== null && !data.some((item) => item.id === form.roleId)) {
      form.roleId = null
    }
  } catch (error) {
    console.error(error)
    agentRoles.value = []
    form.roleId = null
  }
}

async function refreshChatModelStatuses() {
  if (modelStatusLoading.value) return
  modelStatusLoading.value = true
  try {
    const statuses = await fetchChatModelStatuses()
    chatModelStatuses.value = Object.fromEntries(statuses.map((item) => [item.key, item]))
  } catch {
    chatModelStatuses.value = {}
  } finally {
    modelStatusLoading.value = false
  }
}

async function openConversation(id: number): Promise<boolean> {
  followLatest.value = true
  try {
    const { data } = await api.get<ChatConversationRead>(`/chat/history/${id}`)
    resetMaterial()
    if (initialChat && initialChat !== id) leaveEntry()
    stoppedQuestion.value = null
    currentConversationId.value = id
    rememberCurrentConversation(id)
    resetPendingImage()
    clearLocalAttachmentUrls()
    form.subject = data.subject
    form.roleId = null
    previousSubject.value = data.subject
    guidanceStage.value = data.guidance_stage
    currentConversationResolved.value = data.resolved
    messages.value = data.messages.map((item) => ({
      id: item.id,
      hint_id: item.hint_id,
      physics_resources: item.physics_resources,
      role: item.role,
      content: item.content,
      delivery_status: item.delivery_status || 'completed',
      failure_reason: item.failure_reason || null,
      attachment: item.attachment || null,
      assets: item.assets || [],
      suggested_replies: normalizeSuggestedReplies(item.suggested_replies),
      agent_role_snapshot: item.agent_role_snapshot || null,
    }))
    if (data.has_integration_context && data.subject === '物理') await loadMaterial(id)
    loadDraftForCurrentContext()
    await loadAgentRoles(data.subject)
    await preloadMessageAttachments(messages.value)
    resetRecommendations()
    historyOpen.value = false
    queueScrollToBottom()
    return true
  } catch (error) {
    console.error(error)
    toastError('这条学习记录暂时无法打开，请刷新记录后重试。')
    return false
  }
}

function resetResolveDialog() {
  if (resolveSubmitting.value) {
    return
  }
  resolveDialogVisible.value = false
  resolveReflection.value = ''
}

function openResolveDialog() {
  if (!currentConversationId.value || currentConversationResolved.value || sending.value) {
    return
  }
  resolveReflection.value = ''
  resolveDialogVisible.value = true
}

async function completeConversation(skipReflection: boolean) {
  if (!currentConversationId.value || resolveSubmitting.value) {
    return
  }
  if (skipReflection ? !canSkipReflection.value : !canSubmitReflection.value) {
    return
  }
  const reflection = skipReflection ? null : resolveReflection.value.trim()
  resolveSubmitting.value = true
  try {
    const { data } = await api.post<ChatConversationRead>(`/chat/${currentConversationId.value}/resolve`, {
      resolved: true,
      reflection,
    })
    currentConversationResolved.value = data.resolved
    resolveReflection.value = ''
    resolveDialogVisible.value = false
    if (data.incentive?.points_awarded) {
      toastSuccess(`完成思考，成长积分 +${data.incentive.points_awarded}`)
    } else {
      toastSuccess('已完成本次思考')
    }
    await loadIncentiveSummary()
    try {
      await loadConversations()
    } catch (refreshError) {
      console.error(refreshError)
      toast('完成状态已保存，但学习记录暂未刷新。稍后打开历史记录时可再试。', 'warning')
    }
  } catch (error) {
    console.error(error)
    toastError('暂时无法完成本次思考，请稍后重试。你的反思内容仍保留在这里。')
  } finally {
    resolveSubmitting.value = false
  }
}

async function restoreConversation() {
  if (!currentConversationId.value || !currentConversationResolved.value || sending.value || resolveSubmitting.value) {
    return
  }
  resolveSubmitting.value = true
  try {
    const { data } = await api.post<ChatConversationRead>(`/chat/${currentConversationId.value}/resolve`, {
      resolved: false,
      reflection: null,
    })
    currentConversationResolved.value = data.resolved
    toastSuccess('已恢复为继续思考')
    try {
      await loadConversations()
    } catch (refreshError) {
      console.error(refreshError)
      toast('恢复状态已保存，但学习记录暂未刷新。稍后打开历史记录时可再试。', 'warning')
    }
  } catch (error) {
    console.error(error)
    toastError('暂时无法恢复这次思考，请稍后重试。')
  } finally {
    resolveSubmitting.value = false
  }
}

async function loadIncentiveSummary() {
  try {
    incentiveSummary.value = await fetchIncentiveSummary()
  } catch {
    // 激励默认关闭或临时不可用时不影响答疑主链路。
  }
}

function startNewConversation(options: { subject?: string } = {}): boolean {
  if (activeConversationLimitReached.value) {
    toast(`${CONVERSATION_LIMIT_MESSAGE}，再新建。`, 'warning')
    historyOpen.value = true
    showArchived.value = false
    return false
  }
  followLatest.value = true
  resetMaterial()
  leaveEntry()
  currentConversationId.value = null
  rememberCurrentConversation(null)
  currentConversationResolved.value = false
  messages.value = []
  stoppedQuestion.value = null
  guidanceStage.value = 'initial_guidance'
  form.subject = options.subject ?? (selectedSubject.value?.name || chatSubjects.value[0]?.name || '')
  previousSubject.value = form.subject
  resetPendingImage()
  clearLocalAttachmentUrls()
  resetRecommendations()
  historyOpen.value = false
  loadDraftForCurrentContext()
  queueScrollToBottom()
  return true
}


function pickSessionMenuCommand(command: string) {
  sessionMenuOpen.value = false
  handleSessionMenuCommand(command)
}

/* 从更多菜单进入模型选择：先关菜单再打开左上角独立模型弹层 */
function openModelPickerFromMenu() {
  sessionMenuOpen.value = false
  openModelPicker()
}

function handleSessionMenuCommand(command: string) {
  if (command === 'settings') {
    settingsOpen.value = !settingsOpen.value
    return
  }
  if (command === 'guide') {
    openQuickGuide?.()
    return
  }
  if (command === 'history') {
    historyOpen.value = true
    return
  }
  if (command === 'new') {
    startNewConversation()
    return
  }
  if (command === 'notices') {
    noticesOpen.value = true
    return
  }
  if (command === 'model') {
    /* 模型入口已直接绑 openModelPickerFromMenu，此处兜底 */
    openModelPickerFromMenu()
    return
  }
  if (command === 'resolve' && showCompletionAction.value) {
    if (currentConversationResolved.value) {
      void restoreConversation()
    } else {
      openResolveDialog()
    }
    return
  }
}

async function toggleConversationPin(item: ConversationSummary) {
  pinningConversationIds.value = new Set(pinningConversationIds.value).add(item.id)
  try {
    await api.patch(`/chat/${item.id}/pin`, { is_pinned: !item.is_pinned })
    await loadConversations()
  } catch {
    toastError('置顶设置未保存，请稍后重试')
  } finally {
    const pending = new Set(pinningConversationIds.value)
    pending.delete(item.id)
    pinningConversationIds.value = pending
  }
}

async function toggleConversationArchive(item: ConversationSummary) {
  if (sending.value || archivingConversationIds.value.has(item.id)) return
  if (item.is_archived && activeConversationLimitReached.value) {
    toast(`${CONVERSATION_LIMIT_MESSAGE}，再恢复这个对话。`, 'warning')
    return
  }
  archivingConversationIds.value = new Set(archivingConversationIds.value).add(item.id)
  try {
    const { data } = await api.patch<ChatConversationRead>(`/chat/${item.id}/archive`, { is_archived: !item.is_archived })
    item.is_archived = data.is_archived
    if (item.id === currentConversationId.value) rememberCurrentConversation(data.is_archived ? null : item.id)
    toastSuccess(data.is_archived ? '对话已归档，可在“已归档”中查看和恢复' : '对话已恢复到历史记录')
  } catch (error) {
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
    const detailMessage = typeof detail === 'string'
      ? detail
      : (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string'
          ? (detail as { message: string }).message
          : '')
    toastError(detailMessage || '归档设置未保存，请稍后重试')
  } finally {
    const pending = new Set(archivingConversationIds.value)
    pending.delete(item.id)
    archivingConversationIds.value = pending
  }
}

async function deleteConversation(item: ConversationSummary) {
  if (sending.value || deletingConversationIds.value.has(item.id)) {
    return
  }
  const confirmedDelete = await confirmDialog({
    title: '删除对话',
    message: `确认删除“${conversationTopic(item)}”吗？删除后该对话记录将不再显示。`,
    confirmText: '删除',
  })
  if (!confirmedDelete) {
    return
  }

  deletingConversationIds.value = new Set(deletingConversationIds.value).add(item.id)
  try {
    await api.delete(`/chat/${item.id}`)
    removeDraft(buildDraftStorageKey(item.subject, item.id))
    conversations.value = conversations.value.filter((conversation) => conversation.id !== item.id)
    if (currentConversationId.value === item.id) {
      startNewConversation({ subject: form.subject })
    }
    await loadConversations()
    toastSuccess('对话已删除')
  } catch {
    toastError('对话删除失败，请稍后重试')
  } finally {
    const next = new Set(deletingConversationIds.value)
    next.delete(item.id)
    deletingConversationIds.value = next
  }
}

async function handleSubjectChange(nextSubject: string) {
  if (nextSubject === form.subject) return
  const oldSubject = previousSubject.value
  form.subject = nextSubject
  if (!currentConversationId.value || messages.value.length === 0) {
    previousSubject.value = nextSubject
    form.roleId = null
    await loadAgentRoles(nextSubject)
    loadDraftForCurrentContext()
    return
  }

  const switchConfirmed = await confirmDialog({
    title: '新建对话',
    message: '切换学科建议新建对话，避免不同学科上下文混在一起。',
    confirmText: '新建对话',
    cancelText: '留在当前对话',
  })
  if (switchConfirmed) {
    if (!startNewConversation({ subject: nextSubject })) {
      form.subject = oldSubject
      await loadAgentRoles(oldSubject)
      loadDraftForCurrentContext()
      return
    }
    form.roleId = null
    await loadAgentRoles(nextSubject)
  } else {
    form.subject = oldSubject
    await loadAgentRoles(oldSubject)
    loadDraftForCurrentContext()
  }
}

function openSubjectPicker() {
  subjectPickerOpen.value = true
}

async function pickSubject(nextSubject: string) {
  subjectPickerOpen.value = false
  await handleSubjectChange(nextSubject)
}

interface PendingChat {
  requestId: string
  subject: string
  message: string
  conversationId: number | null
  historyLength: number
  deepReasoning: boolean
  modelKey?: string | null
  editMessageId?: number | null
  hadImage?: boolean
  userMessageId?: number
}
let activePendingChat: PendingChat | null = null
let activeChatImage: File | null = null
interface StoppedQuestion {
  bubble: ChatMessageRead
  messageId: number | null
  image: File | null
  draftText?: string
}
const stoppedQuestion = ref<StoppedQuestion | null>(null)
const editQuestionOpen = ref(false)
const editQuestionInput = ref<{ focus: () => void } | null>(null)
const editedQuestionText = ref('')
const canResendEditedQuestion = computed(() => (
  !sending.value && canSendToSelectedModel.value && stoppedQuestion.value
  && latestMessage.value === stoppedQuestion.value.bubble
  && Boolean(editedQuestionText.value.trim() || stoppedQuestion.value.bubble.attachment)
))

function editStoppedQuestion(item: ChatMessageRead) {
  if (sending.value || composerLocked.value || stoppedQuestion.value?.bubble !== item) return
  editedQuestionText.value = stoppedQuestion.value.draftText ?? (item.content === IMAGE_ONLY_PLACEHOLDER ? '' : item.content)
  editQuestionOpen.value = true
}

function resendEditedQuestion() {
  const revision = stoppedQuestion.value
  if (!revision || !canResendEditedQuestion.value) return
  editQuestionOpen.value = false
  void runMessage(undefined, null, { ...revision, text: editedQuestionText.value.trim() })
}

function pendingChatKey(): string {
  return `studyagent:pending-chat:${authStore.user?.id ?? authStore.user?.username ?? 'student'}`
}

function savePendingChat(pending: PendingChat | null) {
  activePendingChat = pending
  try {
    if (pending) window.localStorage.setItem(pendingChatKey(), JSON.stringify(pending))
    else window.localStorage.removeItem(pendingChatKey())
  } catch { /* A restricted WebView may disable storage. */ }
}

async function restorePendingChat(): Promise<boolean> {
  let pending: PendingChat | null = null
  try { pending = JSON.parse(window.localStorage.getItem(pendingChatKey()) || 'null') } catch { /* No saved request. */ }
  if (!pending || typeof pending.requestId !== 'string' || typeof pending.message !== 'string'
    || typeof pending.subject !== 'string' || !Number.isInteger(pending.historyLength) || pending.historyLength < 0) return false
  let recoveredAttachment: ChatMessageAttachment | null = null
  if (pending.conversationId) {
    if (!await openConversation(pending.conversationId)) return false
    recoveredAttachment = messages.value.find(item => item.role === 'user' && item.id === pending.userMessageId)?.attachment ?? null
    messages.value = messages.value.slice(0, pending.historyLength)
  }
  form.subject = pending.subject
  previousSubject.value = pending.subject
  toast('正在恢复上次的回答，离开页面不会中断后台生成。', 'info')
  void runMessage(pending, recoveredAttachment)
  return true
}

async function stopStreaming() {
  const pending = activePendingChat
  if (!pending || stopping.value) return
  stopping.value = true
  const image = activeChatImage
  activeChatImage = null
  savePendingChat(null)
  streamAbortController?.abort()
  streamAbortController = null
  const last = latestMessage.value
  const noVisibleReply = last?.role === 'assistant' && !last.content.trim()
  if (noVisibleReply) messages.value.pop()
  const pendingUser = messages.value[pending.historyLength]
  if (pendingUser?.role === 'user') {
    pendingUser.delivery_status = 'cancelled'
    pendingUser.failure_reason = '本次生成已停止'
  }
  try {
    const { data } = await api.delete<{ editable: boolean; message_id: number | null; conversation_id: number | null }>(
      `/chat/requests/${encodeURIComponent(pending.requestId)}`,
    )
    if (messages.value[pending.historyLength] !== pendingUser) return
    if (data.conversation_id) {
      currentConversationId.value = data.conversation_id
      rememberCurrentConversation(data.conversation_id)
      void loadConversations().catch(console.error)
    }
    if (data.editable && noVisibleReply && pendingUser?.role === 'user') {
      const messageId = data.message_id ?? pending.editMessageId ?? null
      stoppedQuestion.value = { bubble: pendingUser, messageId, image: messageId ? null : image }
      screenReaderAnnouncement.value = '已停止本次生成，可以编辑问题后重新发送。'
    } else {
      screenReaderAnnouncement.value = '已停止本次生成。'
      if (noVisibleReply && data.conversation_id && data.message_id) {
        const { data: history } = await api.get<ChatConversationRead>(`/chat/history/${data.conversation_id}`)
        const index = history.messages.findIndex((item) => item.id === data.message_id)
        const reply = index >= 0 ? history.messages[index + 1] : undefined
        if (pendingUser && latestMessage.value === pendingUser && reply?.role === 'assistant') {
          pendingUser.delivery_status = history.messages[index].delivery_status
          pendingUser.failure_reason = history.messages[index].failure_reason
          messages.value.push(reply)
          void preloadAssets(reply.assets || [])
        }
      }
    }
    toast('已停止本次生成', 'info')
  } catch {
    toast('停止请求或回复状态暂未确认，请在学习记录中查看。', 'warning')
  } finally {
    stopping.value = false
    sending.value = false
    void loadChatModels()
  }
}

function messageDeliveryLabel(item: ChatMessageRead): string {
  if (item.role === 'assistant' && item.delivery_status === 'unsettled') return '回答已保存，额度结算未确认。'
  if (item.role !== 'user') return ''
  if (item.delivery_status === 'failed') return '本次答疑未完成'
  if (item.delivery_status === 'cancelled') return '已停止'
  if (item.delivery_status === 'pending') return '发送中…'
  return ''
}

function getLastUserMessage(): string {
  for (let index = messages.value.length - 1; index >= 0; index -= 1) {
    const item = messages.value[index]
    const content = item.content.trim()
    if (item.role === 'user' && (item.delivery_status || 'completed') === 'completed'
      && content && content !== IMAGE_ONLY_PLACEHOLDER) {
      return item.content.trim()
    }
  }
  return ''
}

function isLocalPreviewUrl(url?: string | null): boolean {
  return typeof url === 'string' && (url.startsWith('blob:') || url.startsWith('data:'))
}

function trackLocalAttachmentUrl(url?: string | null) {
  if (url && isLocalPreviewUrl(url)) {
    localAttachmentUrls.add(url)
  }
}

function revokeLocalAttachmentUrl(url?: string | null) {
  if (!url || !isLocalPreviewUrl(url)) {
    return
  }
  URL.revokeObjectURL(url)
  localAttachmentUrls.delete(url)
}

function clearLocalAttachmentUrls() {
  localAttachmentUrls.forEach((url) => {
    URL.revokeObjectURL(url)
  })
  localAttachmentUrls.clear()
}

function resetPendingImage(options: { preservePreview?: boolean } = {}) {
  draftImageLoad += 1
  draftImageStatus.value = null
  const currentPreviewUrl = pendingImagePreviewUrl.value
  if (options.preservePreview) {
    trackLocalAttachmentUrl(currentPreviewUrl)
  } else {
    revokeLocalAttachmentUrl(currentPreviewUrl)
  }
  pendingImageFile.value = null
  draftImageMessageId.value = null
  pendingImagePreviewUrl.value = ''
  if (cameraInputRef.value) {
    cameraInputRef.value.value = ''
  }
  if (galleryInputRef.value) {
    galleryInputRef.value.value = ''
  }
  if (fileInputRef.value) {
    fileInputRef.value.value = ''
  }
}

function disconnectCropResizeObserver() {
  cropResizeObserver?.disconnect()
  cropResizeObserver = null
}

function resetCropDialog() {
  disconnectCropResizeObserver()
  cropRotateToken += 1
  revokeLocalAttachmentUrl(cropRotatedUrl.value)
  revokeLocalAttachmentUrl(cropSourceUrl.value)
  cropDialogVisible.value = false
  cropSourceFile.value = null
  cropSourceUrl.value = ''
  cropRotatedUrl.value = ''
  cropRotation.value = 0
  cropImageReady.value = false
  cropRotating.value = false
  cropDragging.value = false
  cropApplying.value = false
  cropStageSize.width = 0
  cropStageSize.height = 0
  cropNaturalSize.width = 0
  cropNaturalSize.height = 0
  cropPointerStart = null
}

function cancelCropDialog() {
  if (cropApplying.value) {
    return
  }
  cropDialogVisible.value = false
}

function handleCropDialogClosed() {
  if (!cropDialogVisible.value) {
    resetCropDialog()
  }
}

function updatePendingImage(file: File, remember = true, messageId: number | null = null) {
  resetPendingImage()
  pendingImageFile.value = file
  draftImageMessageId.value = messageId
  pendingImagePreviewUrl.value = URL.createObjectURL(file)
  if (remember) rememberDraftImage(buildDraftStorageKey())
}

function triggerCameraCapture() {
  if (!sending.value) {
    cameraInputRef.value?.click()
  }
}

function triggerGalleryPicker() {
  if (!sending.value) {
    galleryInputRef.value?.click()
  }
}

async function handleImageSelection(event: Event) {
  const input = event.target as HTMLInputElement | null
  const file = input?.files?.[0]
  if (input) input.value = ''
  if (!file) {
    return
  }
  const storageKey = buildDraftStorageKey()
  try {
    const prepared = await prepareChatImageUpload(file)
    if (storageKey !== buildDraftStorageKey()) return
    prepared.qualityWarnings.forEach((qualityWarning) => {
      toast(qualityWarning, 'warning')
    })
    openCropDialog(prepared.file)
  } catch (error) {
    console.error(error)
    toastError(safeImageFailureMessage(error, '图片处理失败，请重试'))
  }
}

function removePendingImage() {
  resetPendingImage()
  removeDraftStorageValue(`${buildDraftStorageKey()}:image`)
  persistDraft(form.message)
}

function openCropDialog(file: File) {
  resetCropDialog()
  cropSourceFile.value = file
  cropSourceUrl.value = URL.createObjectURL(file)
  cropDialogVisible.value = true
}

function loadImageElement(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image()
    image.onload = () => resolve(image)
    image.onerror = () => reject(new Error('图片裁剪失败，请重试'))
    image.src = src
  })
}

function initializeCropSelection() {
  const image = cropImageRef.value
  if (!image || image.clientWidth <= 0 || image.clientHeight <= 0 || image.naturalWidth <= 0 || image.naturalHeight <= 0) {
    return
  }
  const width = Math.max(1, Math.round(image.clientWidth))
  const height = Math.max(1, Math.round(image.clientHeight))
  cropStageSize.width = width
  cropStageSize.height = height
  cropNaturalSize.width = image.naturalWidth
  cropNaturalSize.height = image.naturalHeight
  const initial = defaultCropRect({ width, height })
  cropSelection.x = initial.x
  cropSelection.y = initial.y
  cropSelection.width = initial.width
  cropSelection.height = initial.height
  cropImageReady.value = true
  observeCropImageResize(image)
}

function observeCropImageResize(image: HTMLImageElement) {
  disconnectCropResizeObserver()
  if (typeof ResizeObserver === 'undefined') {
    return
  }
  cropResizeObserver = new ResizeObserver(() => {
    const target = cropImageRef.value
    if (!target || !cropImageReady.value || cropPointerStart) {
      return
    }
    const nextWidth = Math.max(1, Math.round(target.clientWidth))
    const nextHeight = Math.max(1, Math.round(target.clientHeight))
    if (nextWidth === cropStageSize.width && nextHeight === cropStageSize.height) {
      return
    }
    const scaled = scaleCropRect(
      { ...cropSelection },
      { width: cropStageSize.width, height: cropStageSize.height },
      { width: nextWidth, height: nextHeight },
    )
    cropStageSize.width = nextWidth
    cropStageSize.height = nextHeight
    cropSelection.x = scaled.x
    cropSelection.y = scaled.y
    cropSelection.width = scaled.width
    cropSelection.height = scaled.height
  })
  cropResizeObserver.observe(image)
}

function resetCropSelection() {
  if (cropApplying.value || cropRotating.value) {
    return
  }
  initializeCropSelection()
}

async function rotateCropImage() {
  if (!cropSourceUrl.value || !cropSourceFile.value || cropApplying.value || cropRotating.value) {
    return
  }
  const nextRotation = ((cropRotation.value + 90) % 360) as CropRotation
  const token = ++cropRotateToken
  cropRotating.value = true
  cropImageReady.value = false
  try {
    if (nextRotation === 0) {
      revokeLocalAttachmentUrl(cropRotatedUrl.value)
      cropRotatedUrl.value = ''
      cropRotation.value = 0
      return
    }
    const sourceImage = await loadImageElement(cropSourceUrl.value)
    if (token !== cropRotateToken) {
      return
    }
    const mimeType = cropSourceFile.value.type === 'image/png' ? 'image/png' : 'image/jpeg'
    const rotatedBlob = await createRotatedImageBlob(sourceImage, nextRotation, mimeType)
    if (token !== cropRotateToken) {
      return
    }
    const nextUrl = URL.createObjectURL(rotatedBlob)
    revokeLocalAttachmentUrl(cropRotatedUrl.value)
    cropRotatedUrl.value = nextUrl
    cropRotation.value = nextRotation
  } catch (error) {
    console.error(error)
    cropImageReady.value = Boolean(cropImageRef.value?.naturalWidth)
    toastError(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
  } finally {
    if (token === cropRotateToken) {
      cropRotating.value = false
    }
  }
}

function cropSelectionStyle() {
  return {
    left: `${cropSelection.x}px`,
    top: `${cropSelection.y}px`,
    width: `${cropSelection.width}px`,
    height: `${cropSelection.height}px`,
  }
}

function cropPointerPosition(event: PointerEvent) {
  const image = cropImageRef.value
  if (!image) {
    return { x: 0, y: 0 }
  }
  const bounds = image.getBoundingClientRect()
  return {
    x: Math.max(0, Math.min(event.clientX - bounds.left, bounds.width)),
    y: Math.max(0, Math.min(event.clientY - bounds.top, bounds.height)),
  }
}

function cropBounds(): ImageSize {
  const image = cropImageRef.value
  return {
    width: Math.max(1, Math.round(image?.clientWidth || cropStageSize.width || 1)),
    height: Math.max(1, Math.round(image?.clientHeight || cropStageSize.height || 1)),
  }
}

function clampPreviewCrop(rect: CropRect): CropRect {
  const bounds = cropBounds()
  const x = Math.max(0, Math.min(rect.x, bounds.width - 1))
  const y = Math.max(0, Math.min(rect.y, bounds.height - 1))
  return {
    x,
    y,
    width: Math.max(1, Math.min(rect.width, bounds.width - x)),
    height: Math.max(1, Math.min(rect.height, bounds.height - y)),
  }
}

function setCropSelection(rect: CropRect) {
  const next = clampPreviewCrop(rect)
  cropSelection.x = Math.round(next.x)
  cropSelection.y = Math.round(next.y)
  cropSelection.width = Math.round(next.width)
  cropSelection.height = Math.round(next.height)
}

function shouldIgnoreCropPointer(event: PointerEvent): boolean {
  if (cropApplying.value || cropRotating.value || !cropImageReady.value) {
    return true
  }
  if (event.pointerType === 'mouse' && event.button !== 0) {
    return true
  }
  if (cropPointerStart && cropPointerStart.pointerId !== event.pointerId) {
    return true
  }
  return false
}

function captureCropPointer(pointerId: number) {
  try {
    cropStageRef.value?.setPointerCapture(pointerId)
  } catch {
    // Older WebViews or synthetic events may reject pointer capture.
  }
}

function releaseCropPointer(pointerId: number) {
  try {
    if (cropStageRef.value?.hasPointerCapture?.(pointerId)) {
      cropStageRef.value.releasePointerCapture(pointerId)
    } else {
      cropStageRef.value?.releasePointerCapture(pointerId)
    }
  } catch {
    // Ignore release errors when pointer capture was not active.
  }
}

function startCropDraw(event: PointerEvent) {
  if (shouldIgnoreCropPointer(event)) {
    return
  }
  event.preventDefault()
  const point = cropPointerPosition(event)
  cropPointerStart = {
    pointerId: event.pointerId,
    mode: 'draw',
    x: point.x,
    y: point.y,
    initial: { ...cropSelection },
  }
  cropDragging.value = true
  setCropSelection({ x: point.x, y: point.y, width: 1, height: 1 })
  captureCropPointer(event.pointerId)
}

function startCropMove(event: PointerEvent) {
  if (shouldIgnoreCropPointer(event)) {
    return
  }
  event.preventDefault()
  event.stopPropagation()
  const point = cropPointerPosition(event)
  cropPointerStart = {
    pointerId: event.pointerId,
    mode: 'move',
    x: point.x,
    y: point.y,
    initial: { ...cropSelection },
  }
  cropDragging.value = true
  captureCropPointer(event.pointerId)
}

function startCropResize(event: PointerEvent, handle: CropHandle) {
  if (shouldIgnoreCropPointer(event)) {
    return
  }
  event.preventDefault()
  event.stopPropagation()
  const point = cropPointerPosition(event)
  cropPointerStart = {
    pointerId: event.pointerId,
    mode: 'resize',
    handle,
    x: point.x,
    y: point.y,
    initial: { ...cropSelection },
  }
  cropDragging.value = true
  captureCropPointer(event.pointerId)
}

function updateCropSelection(event: PointerEvent) {
  if (!cropPointerStart || cropPointerStart.pointerId !== event.pointerId) {
    return
  }
  const point = cropPointerPosition(event)
  const start = cropPointerStart
  const bounds = cropBounds()
  if (start.mode === 'draw') {
    const x = Math.min(start.x, point.x)
    const y = Math.min(start.y, point.y)
    setCropSelection({
      x,
      y,
      width: Math.abs(point.x - start.x),
      height: Math.abs(point.y - start.y),
    })
    return
  }
  if (start.mode === 'move') {
    setCropSelection(moveCropRect(start.initial, point.x - start.x, point.y - start.y, bounds))
    return
  }
  setCropSelection(
    resizeCropRect(start.initial, start.handle || 'se', point.x - start.x, point.y - start.y, bounds),
  )
}

function endCropInteraction(event: PointerEvent) {
  if (!cropPointerStart || cropPointerStart.pointerId !== event.pointerId) {
    return
  }
  const finished = cropPointerStart
  releaseCropPointer(finished.pointerId)
  cropPointerStart = null
  cropDragging.value = false
  if (finished.mode === 'draw' && (cropSelection.width < 20 || cropSelection.height < 20)) {
    setCropSelection(finished.initial)
  }
  event.stopPropagation()
}

async function useOriginalCropSource() {
  if (!cropDialogVisible.value || !cropSourceFile.value || cropApplying.value || cropRotating.value) {
    return
  }
  if (cropRotation.value === 0) {
    updatePendingImage(cropSourceFile.value)
    cropDialogVisible.value = false
    return
  }
  const image = cropImageRef.value
  if (!image || !cropImageReady.value) {
    updatePendingImage(cropSourceFile.value)
    cropDialogVisible.value = false
    return
  }
  cropApplying.value = true
  try {
    const rotatedFile = await createCroppedImageFile(
      cropSourceFile.value,
      image,
      { x: 0, y: 0, width: image.naturalWidth, height: image.naturalHeight },
      {
        maxLongEdge: MAX_CHAT_IMAGE_LONG_EDGE,
        maxBytes: MAX_CHAT_IMAGE_BYTES,
        suffix: 'rotated',
      },
    )
    updatePendingImage(rotatedFile)
    cropDialogVisible.value = false
    toastSuccess('已按旋转后的原图准备上传')
  } catch (error) {
    console.error(error)
    toastError(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
    cropApplying.value = false
  }
}

async function applyImageCrop() {
  if (!cropDialogVisible.value || cropApplying.value || cropRotating.value) {
    return
  }
  const file = cropSourceFile.value
  const image = cropImageRef.value
  if (!file || !image || !cropImageReady.value) {
    return
  }
  cropApplying.value = true
  try {
    const naturalRect = previewRectToNaturalRect(
      { ...cropSelection },
      { width: image.clientWidth, height: image.clientHeight },
      { width: image.naturalWidth, height: image.naturalHeight },
    )
    const croppedFile = await createCroppedImageFile(file, image, naturalRect, {
      maxLongEdge: MAX_CHAT_IMAGE_LONG_EDGE,
      maxBytes: MAX_CHAT_IMAGE_BYTES,
    })
    updatePendingImage(croppedFile)
    cropDialogVisible.value = false
    toastSuccess('已裁剪图片，将上传选中区域')
  } catch (error) {
    console.error(error)
    toastError(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
    cropApplying.value = false
  }
}

function messageAttachmentSrc(attachment?: ChatMessageAttachment | null): string {
  if (!attachment?.url) {
    return ''
  }
  return isLocalPreviewUrl(attachment.url) ? attachment.url : assetUrl(attachment)
}

async function preloadMessageAttachments(items: ChatMessageRead[]) {
  const attachments = items.flatMap((item) => {
    if (!item.attachment?.content_type.startsWith('image/') || isLocalPreviewUrl(item.attachment.url)) {
      return []
    }
    return [item.attachment]
  })
  const messageAssets = items.flatMap((item) => item.assets || [])
  const assets = [...attachments, ...messageAssets]
  if (assets.length) {
    await preloadAssets(assets)
  }
}

async function openMessageAttachment(attachment?: ChatMessageAttachment | null) {
  if (!attachment?.url) return
  previewAttachment.value = attachment
  imagePreviewVisible.value = true
  imagePreviewZoom.value = 1
  imagePreviewUrl.value = ''
  imagePreviewError.value = ''
  try {
    const url = isLocalPreviewUrl(attachment.url) ? attachment.url : await ensureAssetUrl(attachment)
    if (previewAttachment.value?.url === attachment.url) imagePreviewUrl.value = url
  } catch {
    imagePreviewError.value = '图片加载失败，请重试'
  }
}

function resetRecommendations() {
  recommendationPool.value = []
  recommendationOffset.value = 0
  recommendationSeed.value = ''
  recommendationSeedMode.value = ''
  recommendationError.value = ''
}

function resourceTypeLabel(value: string) {
  return resourceTypeOptions.find((item) => item.value === value)?.label || value
}

function stageLabel(value: string) {
  return GUIDANCE_STAGE_LABELS[value] || value
}

function conversationTopic(item: ConversationSummary) {
  return item.topic?.trim() || `${item.subject}答疑`
}

function difficultyLabel(value?: string | null) {
  if (!value) {
    return ''
  }
  return difficultyOptions.find((item) => item.value === value)?.label || value
}

function gradeLabel(value?: number | null) {
  if (!value) {
    return ''
  }
  const labels: Record<number, string> = {
    1: '高一',
    2: '高二',
    3: '高三',
  }
  return labels[value] || `${value}年级`
}

function recommendationMeta(item: QuestionRecommendation): string[] {
  const meta: string[] = [resourceTypeLabel(item.resource_type)]
  if (item.grade) {
    meta.push(gradeLabel(item.grade))
  }
  if (item.chapter) {
    meta.push(item.chapter)
  }
  if (item.section) {
    meta.push(item.section)
  }
  if (item.difficulty) {
    meta.push(`难度 ${difficultyLabel(item.difficulty)}`)
  }
  return meta
}

function buildInlineAssets(assets: KnowledgeAsset[]): InlineRichTextAsset[] {
  return assets.map((asset) => ({
    asset,
    src: asset.content_type.startsWith('image/') ? assetUrl(asset) : '',
  }))
}

function renderMessageBody(content: string, assets: KnowledgeAsset[] = []): string {
  return renderRichText(content, { inlineAssets: buildInlineAssets(assets), scrollTables: true })
}

function imageAssets(item: QuestionRecommendation): KnowledgeAsset[] {
  const inlineAssetIds = collectInlineAssetIds(item.question_text, item.assets)
  return item.assets.filter((asset) => asset.content_type.startsWith('image/') && !inlineAssetIds.has(asset.asset_id))
}

function otherAssets(item: QuestionRecommendation): KnowledgeAsset[] {
  return item.assets.filter((asset) => !asset.content_type.startsWith('image/'))
}

function recommendationTitle(item: QuestionRecommendation): string {
  if (item.question_number) {
    return `第${item.question_number}题`
  }
  return '推荐练习'
}

function recommendationDetail(error: unknown): string {
  if (isOffline()) {
    return '网络连接已断开，恢复网络后可重新获取练习题'
  }
  const status = requestStatus(error)
  if (status === 429) {
    return '练习推荐请求较多，请稍后再试'
  }
  if (status && status >= 500) {
    return '练习推荐服务暂时繁忙，请稍后再试'
  }
  return '推荐题获取失败，请稍后重试'
}

function recommendationModeLabel(mode: RecommendationMode): string {
  return mode === 'context' ? '当前问答上下文' : '学生关键词'
}

function currentRecommendationContextLabel(): string {
  const latestUserMessage = getLastUserMessage()
  if (latestUserMessage) {
    return latestUserMessage
  }
  const currentConversation = conversations.value.find((item) => item.id === currentConversationId.value)
  if (currentConversation) {
    return conversationTopic(currentConversation)
  }
  return '当前问答上下文'
}

function chatBanFailureMessage(error: unknown): string | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  const message = typeof detail === 'string' ? detail : requestErrorMessage(error)
  return requestStatus(error) === 403
    && (message.startsWith('你因违规使用答疑平台 AI 功能') || message.startsWith('问答权限已暂停'))
    ? message : null
}

function showChatBanNotice(message: string) {
  chatBanDialogMessage.value = message
  chatBanDialogVisible.value = true
}

async function refreshChatPermissionNotice() {
  try {
    await authStore.fetchProfile()
    if (authStore.user?.chat_banned && authStore.user.chat_ban_message) {
      showChatBanNotice(authStore.user.chat_ban_message)
    }
  } catch (error) {
    console.error('问答权限状态暂时无法刷新', error)
  }
}

function openChatBanAppeal() {
  chatBanDialogVisible.value = false
  void router.push(`${accountPath.value}/feedback`)
}

function chatFailureMessage(error: unknown): string {
  const message = requestErrorMessage(error)
  if (error instanceof StreamResponseError) {
    if (error.code === 'topic_classifier_unavailable') return message
    if (error.code === 'math_followup_repair_unavailable') return message
    if (error.code === 'quota_settlement_unconfirmed') return message
    if (error.code === 'selected_model_unavailable') return `${message} 草稿已保留。`
    if (error.code === 'upstream_busy') return '答疑服务暂时繁忙，请稍后重试。'
    if (error.code === 'upstream_quota') return `${MODEL_UNAVAILABLE}，可以切换模型。草稿已保留。`
    if (error.code === 'upstream_connection_failed') return '答疑服务连接中断或超时，请稍后重试。'
    if (error.code === 'chat_resume_not_found') return '暂时无法确认上次回复，请先在学习记录中查看。'
    if (error.code === 'llm_quota_exhausted' && error.status === 429) return `${message} 可以切换模型。草稿已保留。`
    if (error.code === 'llm_quota_unavailable' && error.status === 503) return '暂时无法检查本站额度，请稍后重试。'
  }
  if (message === '模型调用失败，请联系管理员老师或稍后再试。'
    || message === '图片识别失败，请联系管理员老师或稍后再试。') return message
  if (message === 'Password change required') {
    return '请返回统一目录页处理账号状态，再继续提问。草稿已保留。'
  }
  if (message === 'Question is not a supported academic prompt') {
    return '当前只支持学科相关问题，请换一个和学习内容相关的问题再试。草稿已保留。'
  }
  if (isOffline()) {
    return '网络连接已断开，恢复网络后可以重新发送。草稿已保留。'
  }
  const status = requestStatus(error)
  if (status === 429) {
    return '当前提问较多，请稍等片刻再发送。草稿已保留。'
  }
  if (status === 409) {
    // 409 的文案是后端按场景给出的可执行提示（对话数已满 / 已归档 / 已解决），
    // 直接转给学生，不要替换成笼统的“稍后重试”。
    return message ? `${message} 草稿已保留。` : '当前对话状态不允许发送，请先归档或恢复对话。草稿已保留。'
  }
  if (status === 403) {
    const banMessage = chatBanFailureMessage(error)
    if (banMessage) {
      return `${banMessage} 草稿已保留。`
    }
    return '当前账号暂时无法发送问题，请联系老师或管理员。草稿已保留。'
  }
  if (status && status >= 500) {
    return '答疑服务暂时繁忙，请稍后重新发送。草稿已保留。'
  }
  if (message === 'SSE stream interrupted before completion') {
    return '回复连接中断，请重新发送或稍后再试。草稿已保留。'
  }
  return '暂时无法发送问题，请稍后重试。草稿已保留。'
}

async function requestRecommendations(options: { silent?: boolean } = {}) {
  if (!selectedSubject.value) return
  recommendationLoading.value = true
  recommendationError.value = ''
  recommendationOffset.value = 0
  try {
    const payload = recommendationMode.value === 'context'
      ? {
          subject: form.subject,
          recommendation_mode: 'context' as const,
          conversation_id: currentConversationId.value,
          limit: RECOMMENDATION_FETCH_LIMIT,
          difficulty_preference: recommendationDifficulty.value,
        }
      : {
          subject: form.subject,
          recommendation_mode: 'keyword' as const,
          question: recommendationKeyword.value.trim(),
          limit: RECOMMENDATION_FETCH_LIMIT,
          difficulty_preference: recommendationDifficulty.value,
        }

    if (recommendationMode.value === 'context' && !currentConversationId.value) {
      if (!options.silent) {
        toast('请先发送至少一条消息，再按当前问答上下文推荐题目', 'info')
      }
      recommendationLoading.value = false
      return
    }
    if (recommendationMode.value === 'keyword' && recommendationKeyword.value.trim().length < 2) {
      if (!options.silent) {
        toast('请输入至少 2 个字的关键词', 'info')
      }
      recommendationLoading.value = false
      return
    }

    recommendationSeed.value = recommendationMode.value === 'context'
      ? currentRecommendationContextLabel()
      : recommendationKeyword.value.trim()
    recommendationSeedMode.value = recommendationMode.value

    const data = await fetchQuestionRecommendations(payload)
    recommendationPool.value = data
    await preloadAssets(data.flatMap((item) => item.assets))
    if (!data.length) {
      recommendationError.value = '暂时没有匹配到可推荐的练习题'
      if (!options.silent) {
        toast(recommendationError.value, 'info')
      }
    }
  } catch (error) {
    recommendationPool.value = []
    const banMessage = chatBanFailureMessage(error)
    if (banMessage) {
      recommendationError.value = banMessage
      showChatBanNotice(banMessage)
      return
    }
    recommendationError.value = recommendationDetail(error)
    if (!options.silent) {
      toastError(recommendationError.value)
    }
  } finally {
    recommendationLoading.value = false
  }
}

function refreshRecommendations() {
  void requestRecommendations()
}

function switchRecommendationDifficulty(nextDifficulty: 'basic' | 'standard' | 'advanced') {
  if (recommendationDifficulty.value === nextDifficulty || recommendationLoading.value) {
    return
  }
  recommendationDifficulty.value = nextDifficulty
  if (recommendationSeedMode.value) {
    void requestRecommendations({ silent: true })
  }
}

function changeRecommendationMode(nextMode: RecommendationMode) {
  if (recommendationMode.value === nextMode) {
    return
  }
  recommendationMode.value = nextMode
  resetRecommendations()
}

function rotateRecommendations() {
  if (recommendationLoading.value) {
    return
  }
  const nextOffset = recommendationOffset.value + RECOMMENDATION_PAGE_SIZE
  if (nextOffset < recommendationPool.value.length) {
    recommendationOffset.value = nextOffset
    return
  }
  if (recommendationSeedMode.value) {
    void requestRecommendations({ silent: true })
  }
}

function applyRecommendationToInput(item: QuestionRecommendation) {
  const prefix = item.contains_images
    ? '请围绕下面这道题继续引导我。注意：题图我会自己看，你先基于题干文字帮助我梳理思路：'
    : '请围绕下面这道题继续引导我，不要直接给答案：'
  form.message = `${prefix}\n${item.question_text}`
  toastSuccess('题目已带入输入框，可继续追问')
}

function normalizeSuggestedReplies(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return []
  }
  const replies: string[] = []
  const seen = new Set<string>()
  value.forEach((item) => {
    const reply = String(item || '').trim()
    if (!reply || seen.has(reply)) {
      return
    }
    replies.push(reply)
    seen.add(reply)
  })
  return replies.slice(0, 3)
}

function clearActiveSuggestedReplies() {
  const last = messages.value[messages.value.length - 1]
  if (last?.role === 'assistant') {
    last.suggested_replies = []
  }
}

function canShowSuggestedReplies(index: number, item: ChatMessageRead): boolean {
  return item.role === 'assistant'
    && index === messages.value.length - 1
    && !sending.value
    && Boolean(selectedSubject.value)
    && !form.message.trim() && !pendingImageFile.value && !composerLocked.value
    && normalizeSuggestedReplies(item.suggested_replies).length > 0
}

async function sendSuggestedReply(reply: string) {
  const message = reply.trim()
  if (!message || sending.value || composerLocked.value || form.message.trim() || pendingImageFile.value) {
    return
  }
  clearActiveSuggestedReplies()
  form.message = message
  await nextTick()
  await sendMessage()
}

async function sendMessage() {
  if (matchesSubmittedDraft.value) return
  await runMessage()
}

async function retryFailedQuestion() {
  const draft = submittedDraft.value
  const question = latestFailedQuestion.value
  if (!draft || !question || !canRetryQuestion.value) return
  messages.value.splice(messages.value.indexOf(question))
  await runMessage(undefined, question.attachment ?? null, undefined, { ...draft, userMessageId: retryMessageId.value ?? undefined })
}

function closeActiveReplyPreview() {
  activeReplyController?.abort()
  activeReplyController = null
  activeReplyConflict.value = null
}

async function viewActiveReply() {
  const requestId = activeReplyConflict.value?.requestId
  if (!requestId || activeReplyController || activeReply.stopping) return
  const controller = new AbortController()
  activeReplyController = controller
  Object.assign(activeReply, { content: '', assets: [], error: '', viewing: true, finished: false })
  try {
    await streamChat({ subject: form.subject, message: '' }, ({ event, data }) => {
      if (activeReplyController !== controller) return
      if (event === 'restart') activeReply.content = ''
      if (event === 'chunk' && typeof data.content === 'string') activeReply.content += data.content
      if (event === 'done') {
        if (typeof data.content === 'string') activeReply.content = data.content
        if (Array.isArray(data.assets)) {
          activeReply.assets = data.assets as KnowledgeAsset[]
          void preloadAssets(activeReply.assets)
        }
      }
    }, { signal: controller.signal, resumeRequestId: requestId })
    if (activeReplyController === controller) activeReply.finished = true
  } catch (error) {
    if (!controller.signal.aborted) {
      activeReply.error = requestStatus(error) === 404
        ? '上一条回答已无法续接。你可以到学习记录查看，或返回草稿重新发送。'
        : '暂时无法继续查看上一条回答。草稿已保留。'
    }
  } finally {
    if (activeReplyController === controller) activeReplyController = null
  }
}

async function stopActiveReplyAndSend() {
  const conflict = activeReplyConflict.value
  if (!conflict || activeReply.stopping) return
  activeReply.stopping = true
  activeReply.error = ''
  try {
    if (!activeReply.finished) {
      const { data } = await api.delete<{ stopped: boolean }>(
        `/chat/requests/${encodeURIComponent(conflict.requestId)}`,
      )
      if (!data.stopped) throw new Error('Stop was not confirmed')
    }
  } catch {
    activeReply.error = '暂时无法确认上一条回答已停止。草稿已保留，请稍后重试。'
    return
  } finally {
    activeReply.stopping = false
  }
  if (activeReplyConflict.value !== conflict) return
  closeActiveReplyPreview()
  activeReplyDialog.value = false
  await nextTick()
  await conflict.resend()
}

async function runMessage(
  recovery?: PendingChat,
  recoveredAttachment: ChatMessageAttachment | null = null,
  revision?: StoppedQuestion & { text: string },
  retry?: SubmittedDraft,
) {
  if (!recovery && (revision ? !canResendEditedQuestion.value : !canSend.value)) {
    return
  }
  retryMessageId.value = null
  if (revision) messages.value.pop()
  stoppedQuestion.value = null
  clearActiveSuggestedReplies()
  const draftText = form.message
  const message = revision?.text ?? recovery?.message ?? draftText.trim()
  const submissionDraftKey = activeDraftStorageKey.value || buildDraftStorageKey()
  const image = recovery ? null : revision ? (revision.messageId ? null : revision.image) : pendingImageFile.value
  const attachment = revision ? revision.bubble.attachment : image ? {
    attachment_id: `local-${Date.now()}`,
    filename: image.name,
    content_type: image.type || 'image/*',
    url: pendingImagePreviewUrl.value,
  } satisfies ChatMessageAttachment : recoveredAttachment
  const content = message || (attachment || recovery ? IMAGE_ONLY_PLACEHOLDER : '')
  const pending: PendingChat = recovery ?? {
    requestId: typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `chat-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    subject: form.subject,
    message,
    conversationId: currentConversationId.value,
    historyLength: messages.value.length,
    deepReasoning: form.deepReasoning && canUseDeepReasoning.value,
    modelKey: chosenModel.value?.key ?? null,
    editMessageId: revision?.messageId,
    hadImage: Boolean(attachment),
    userMessageId: retry?.userMessageId,
  }
  savePendingChat(pending)
  activeChatImage = image
  if (!revision) {
    setDraftInput('')
    resetPendingImage({ preservePreview: Boolean(attachment) })
  }
  sending.value = true
  screenReaderAnnouncement.value = '学习助手正在整理回复。'
  const controller = new AbortController()
  streamAbortController = controller
  followLatest.value = true
  messages.value.push({
    role: 'user',
    content,
    delivery_status: 'pending',
    failure_reason: null,
    attachment,
  })
  messages.value.push({ role: 'assistant', content: '', assets: [], suggested_replies: [], deep_reasoning: pending.deepReasoning, pending_reply: true })
  queueScrollToBottom()

  // 后端按句子边界与安全校验闸门成批发射 chunk；这里把已到达的文本平滑成
  // 连续吐字，只改变显示节奏，done 时仍会用服务器最终文本覆盖，内容不受影响。
  const streamMessage = messages.value[messages.value.length - 1]
  const streamSmoother = new StreamSmoother({
    append: (text) => {
      if (streamAbortController !== controller) return
      streamMessage.content += text
      queueScrollToBottom()
    },
  })

  let bodyCompleted = false
  try {
    let roleFallbackNotified = false
    await streamChat(
      {
        subject: form.subject,
        message,
        conversation_id: currentConversationId.value,
        edit_message_id: revision?.messageId,
        llm_model: pending.modelKey,
        explicit_model: Boolean(pending.modelKey),
        deep_reasoning: pending.deepReasoning,
        role_id: form.roleId,
        contextETag: contextETag.value,
        request_id: pending.requestId,
        retry_of: retry?.requestId,
        retry_image_message_id: retry?.imageMessageId || undefined,
        image: retry ? null : image,
      },
      ({ event, data }) => {
        if (controller.signal.aborted || streamAbortController !== controller) return
        if (event === 'meta') {
          const last = messages.value[messages.value.length - 1]
          if (last?.role === 'assistant') last.deep_reasoning = data.deep_reasoning === true
          if (typeof data.conversation_id === 'number') {
            const firstConversation = !pending.conversationId
            currentConversationId.value = data.conversation_id
            rememberCurrentConversation(data.conversation_id)
            pending.conversationId = data.conversation_id
            if (typeof data.user_message_id === 'number') pending.userMessageId = data.user_message_id
            if (!revision) {
              const draftKey = buildDraftStorageKey()
              if (firstConversation && draftKey !== submissionDraftKey) {
                removeDraft(submissionDraftKey)
                activeDraftStorageKey.value = draftKey
                const submittedText = recovery?.message ?? draftText
                if (submittedText.trim() && writeDraftStorageValue(draftKey, submittedText)) {
                  writeDraftPointer(draftKey)
                }
              }
              if (pending.hadImage) rememberDraftImage(draftKey, pending.userMessageId)
              if (pending.userMessageId) rememberDraftSubmission(draftKey, pending)
            }
            savePendingChat(pending)
          }
          if (typeof data.guidance_stage === 'string') {
            guidanceStage.value = data.guidance_stage
          }
          const roleStatus = typeof data.role_status === 'string' ? data.role_status : 'none'
          if (
            form.roleId !== null
            && ['disabled', 'not_found', 'subject_mismatch', 'misconfigured'].includes(roleStatus)
          ) {
            form.roleId = null
            if (!roleFallbackNotified) {
              roleFallbackNotified = true
              toast('所选教学角色当前不可用，已改用默认教学风格', 'warning')
            }
            void loadAgentRoles()
          }
        }
        if (event === 'model_route' && data.fallback === true) {
          screenReaderAnnouncement.value = '默认答疑已改用备用模型。'
          toast('默认答疑已改用备用模型。', 'info')
        }
        if (event === 'restart') {
          const last = messages.value[messages.value.length - 1]
          if (last && last.role === 'assistant') {
            last.content = ''
            last.suggested_replies = []
            last.reasoning_progress = ''
            last.reasoning_elapsed = 0
            last.reasoning_finished = false
            last.learning_summary = ''
            streamSmoother.reset()
            queueScrollToBottom()
          }
        }
        if (event === 'chunk') {
          const last = messages.value[messages.value.length - 1]
          if (last && last.role === 'assistant' && typeof data.content === 'string') {
            if (typeof data.hint_id === 'string') last.hint_id = data.hint_id
            last.pending_reply = false
            // 服务器成批发射的文本先进平滑器，按节奏追加到气泡
            streamSmoother.push(last.content ? data.content : data.content.replace(/^\s+/, ''))
          }
        }
        if (event === 'reasoning_progress') {
          const last = messages.value[messages.value.length - 1]
          if (last?.role === 'assistant' && typeof data.summary === 'string') {
            last.reasoning_progress = data.summary
            if (typeof data.elapsed_seconds === 'number') last.reasoning_elapsed = data.elapsed_seconds
            if (last.pending_reply) last.pending_reply = false
          }
        }
        if (event === 'learning_summary') {
          const last = messages.value[messages.value.length - 1]
          if (last?.role === 'assistant' && typeof data.content === 'string') last.learning_summary = data.content
        }
        if (event === 'done') {
          // 先把平滑器里未显示的余量全部放出，再由服务器最终文本精确覆盖
          streamSmoother.flush()
          const last = messages.value[messages.value.length - 1]
          if (last && last.role === 'assistant' && typeof data.content === 'string') {
            if (Array.isArray(data.assets)) {
              last.assets = data.assets as KnowledgeAsset[]
              void preloadAssets(last.assets)
            }
            last.content = data.content
            if (typeof data.message_id === 'number') last.id = data.message_id
            if (typeof data.hint_id === 'string') last.hint_id = data.hint_id
            last.physics_resources = data.physics_resources === true
            if (typeof data.learning_summary === 'string') last.learning_summary = data.learning_summary
            if (last.deep_reasoning) {
              last.reasoning_finished = true
              last.reasoning_progress = '分析已完成，下面的回复会引导你继续思考。'
            }
            last.suggested_replies = normalizeSuggestedReplies(data.suggested_replies)
            screenReaderAnnouncement.value = `学习助手回复完成：${data.content}`
            queueScrollToBottom()
            // The server persists the body before done. A newer request replaces
            // this controller, so late events cannot update its message or draft.
            bodyCompleted = true
            if (!revision) clearSubmittedDraft(submissionDraftKey)
            savePendingChat(null)
            const userMessage = messages.value[pending.historyLength]
            if (userMessage?.role === 'user') {
              userMessage.delivery_status = 'completed'
              userMessage.failure_reason = null
            }
            if (currentConversationId.value && userMessage?.attachment && isLocalPreviewUrl(userMessage.attachment.url)) {
              void syncSentAttachment(currentConversationId.value, pending.historyLength, userMessage)
            }
            sending.value = false
            void loadConversations().catch(console.error)
            void loadIncentiveSummary().catch(console.error)
            void loadChatModels().catch(console.error)
            resetRecommendations()
          }
        }
        if (event === 'suggested_replies') {
          const last = messages.value[messages.value.length - 1]
          if (last && last.role === 'assistant' && Array.isArray(data.suggested_replies)) {
            last.suggested_replies = normalizeSuggestedReplies(data.suggested_replies)
          }
        }
        if (event === 'incentive') {
          const grant = data as unknown as IncentiveGrant
          if (grant.points_awarded > 0) {
            toastSuccess(`认真思考已记录，成长积分 +${grant.points_awarded}`)
          }
          if (grant.new_badges?.length) {
            toastSuccess(`获得新徽章：${grant.new_badges.join('、')}`)
          }
          void loadIncentiveSummary()
        }
      },
      { signal: controller.signal, retryAttempts: 2, retryDelayMs: 1200, resumeRequestId: recovery?.requestId },
    )
    if (controller.signal.aborted || streamAbortController !== controller) return
    if (bodyCompleted) return
    const last = messages.value[messages.value.length - 1]
    if (last && last.role === 'assistant' && !last.content.trim()) {
      throw new Error('模型调用失败，请联系管理员老师或稍后再试。')
    }
    if (!revision) clearSubmittedDraft(submissionDraftKey)
    savePendingChat(null)
    try {
      await loadConversations()
    } catch (refreshError) {
      console.error(refreshError)
      toast('回复已经完成，但学习记录暂未刷新。稍后打开历史记录时可再试。', 'warning')
    }
    await loadIncentiveSummary()
    await loadChatModels()
    resetRecommendations()
  } catch (error) {
    if (controller.signal.aborted || streamAbortController !== controller) return
    if (bodyCompleted) return
    const last = messages.value[messages.value.length - 1]
    if (error instanceof DOMException && error.name === 'AbortError') {
      if (!revision) clearSubmittedDraft(submissionDraftKey)
      return
    }

    console.error(error)
    // A lost connection keeps its pointer so reopening can attach again.
    const status = requestStatus(error)
    const resendAllowed = error instanceof StreamResponseError && error.resendAllowed
    if (resendAllowed || pending.userMessageId || retry || status === 422 || (error instanceof StreamResponseError
      && ['llm_quota_exhausted', 'llm_quota_unavailable', 'upstream_quota'].includes(error.code ?? ''))) {
      void loadChatModels()
    }
    if (status === 422 || (error instanceof StreamResponseError && error.code === 'upstream_quota')) {
      void refreshChatModelStatuses()
    }
    const retryAdmissionRefused = Boolean(retry && error instanceof StreamResponseError
      && error.code === 'chat_queue_admission_refused')
    const resumeUnavailable = error instanceof StreamResponseError && error.code === 'chat_resume_not_found'
    const settlementUnconfirmed = error instanceof StreamResponseError && error.code === 'quota_settlement_unconfirmed'
    const outcomeUnknown = resumeUnavailable || status === null || status === 408 || status === 502 || status === 504
    if (status !== null) {
      savePendingChat(null)
      if ((recovery || retry || resumeUnavailable || settlementUnconfirmed)
        && pending.conversationId && await openConversation(pending.conversationId)) {
        const index = messages.value.findIndex(item =>
          item.role === 'user' && item.id === pending.userMessageId
          && item.delivery_status === (settlementUnconfirmed ? 'unsettled' : 'completed'),
        )
        if (index >= 0 && messages.value[index + 1]?.role === 'assistant') {
          if (!revision) clearSubmittedDraft(submissionDraftKey)
          screenReaderAnnouncement.value = settlementUnconfirmed
            ? '回答已从学习记录恢复，额度结算未确认。'
            : '上次回复已从学习记录恢复。'
          return
        }
      }
    }
    const failureMessage = chatFailureMessage(error)
    if (requestErrorMessage(error) === '该学科已停用，请选择其他已启用学科。') {
      void loadChatSubjects()
    }
    const generationConflict = error instanceof ChatGenerationInProgressError
    if (!revision || (!generationConflict && !form.message.trim())) {
      restoreSubmittedDraft(
        submissionDraftKey, revision?.text ?? recovery?.message ?? draftText,
        Boolean(pending.hadImage || image || recoveredAttachment), pending.userMessageId,
      )
    }
    if (!revision && !generationConflict && (resendAllowed || pending.userMessageId || recovery || outcomeUnknown)) {
      rememberDraftSubmission(buildDraftStorageKey(), retryAdmissionRefused && retry
        ? { ...pending, requestId: retry.requestId }
        : pending, resendAllowed)
    }
    if (image && !pendingImageFile.value && (!revision || (!generationConflict && !draftText.trim()))) {
      updatePendingImage(image, false, pending.userMessageId ?? 0)
    } else if (!revision && !pendingImageFile.value && (pending.hadImage || recoveredAttachment)) {
      void restoreDraftImage(buildDraftStorageKey())
    }
    if (generationConflict) {
      messages.value.splice(pending.historyLength)
      if (revision) {
        messages.value.push(revision.bubble)
        stoppedQuestion.value = { ...revision, draftText: revision.text }
      }
      activeReplyConflict.value = {
        requestId: error.activeRequestId,
        resend: () => runMessage(undefined, recoveredAttachment, revision, retry),
      }
      Object.assign(activeReply, { content: '', assets: [], error: '', viewing: false, finished: false })
      activeReplyDialog.value = true
      screenReaderAnnouncement.value = '上一条回答仍在生成。草稿已保留。'
      return
    }
    const banMessage = chatBanFailureMessage(error)
    if (banMessage) {
      // No turn was stored by the server; keep the draft without a fake AI reply.
      if (last?.role === 'assistant' && !last.content.trim()) {
        messages.value.pop()
        const pendingUser = messages.value[messages.value.length - 1]
        if (pendingUser?.role === 'user' && pendingUser.content === content) messages.value.pop()
      }
      screenReaderAnnouncement.value = banMessage
      showChatBanNotice(banMessage)
      void authStore.fetchProfile().catch((profileError) => console.error(profileError))
      return
    }
    if (retryAdmissionRefused && retry?.userMessageId) {
      retryMessageId.value = retry.userMessageId
    }
    const quotaRejectedBeforeTurn = !pending.userMessageId && error instanceof StreamResponseError
      && ['llm_quota_exhausted', 'llm_quota_unavailable'].includes(error.code ?? '')
    if (quotaRejectedBeforeTurn) messages.value.splice(pending.historyLength)
    const failedUser = messages.value[pending.historyLength]
    if (failedUser?.role === 'user') {
      failedUser.id = pending.userMessageId
      failedUser.delivery_status = 'failed'
      failedUser.failure_reason = failureMessage
      if (pending.userMessageId && error instanceof StreamResponseError && error.retryAllowed) {
        retryMessageId.value = pending.userMessageId
      }
    }
    if (last?.role === 'assistant' && !quotaRejectedBeforeTurn) {
      last.error = failureMessage
      last.suggested_replies = []
    }
    screenReaderAnnouncement.value = failureMessage
    toastError(failureMessage)
  } finally {
    // 出错/中止时已到达的文本要完整显示；定时器必须停止，避免悬空引用
    streamSmoother.flush()
    streamSmoother.dispose()
    if (streamAbortController === controller) {
      streamAbortController = null
      activeChatImage = null
      sending.value = false
    }
  }
}

onBeforeUnmount(() => {
  resetMaterial()
  window.removeEventListener('studyagent:freeze',freezeChat)
  window.removeEventListener('studyagent:visible',recheckMaterial)
  closeActiveReplyPreview()
  document.removeEventListener('visibilitychange', refreshSubjectsOnFocus)
  if (modelStatusTimer) {
    window.clearInterval(modelStatusTimer)
    modelStatusTimer = null
  }
  // Leaving the page detaches this viewer; only the Stop button cancels the job.
  streamAbortController?.abort()
  streamAbortController = null
  resetResolveDialog()
  resetCropDialog()
  resetPendingImage()
  clearLocalAttachmentUrls()
})

onMounted(async () => {
  window.addEventListener('studyagent:freeze',freezeChat)
  window.addEventListener('studyagent:visible',recheckMaterial)
  restoreChatModelChoice()
  void refreshChatPermissionNotice()
  void loadNotifications()
  document.addEventListener('visibilitychange', refreshSubjectsOnFocus)
  await Promise.all([loadChatSubjects({ initial: true }), loadChatModels()])
  try {
    await loadConversations()
  } catch (error) {
    console.error(error)
    toast('学习记录暂时无法加载，不影响开始新的提问。', 'warning')
  }
  const restoredPending = initialChat ? await openConversation(initialChat) : await restorePendingChat()
  if (initialChat && !restoredPending) { contextUnavailable.value = true; return }
  if (initialChat) requestAnimationFrame(() => restorePosition(chatStreamRef.value))
  const restoredDraft = restoredPending || await restoreLatestDraftContext() || await restoreLastConversation()
  if (!restoredDraft) {
    loadDraftForCurrentContext()
  }
  await loadAgentRoles(form.subject)
  void refreshChatModelStatuses()
  modelStatusTimer = window.setInterval(() => {
    void refreshChatModelStatuses()
  }, MODEL_STATUS_REFRESH_MS)
  await loadIncentiveSummary()
})
</script>

<template>
  <section class="student-page-grid student-study-page">
    <section class="chat-panel study-surface">
      <header class="study-session-header">
        <button v-if="returnLink" class="ghost-button campus-return" @click="returnToSource">返回{{ returnLink.startsWith('/physics/') ? '练习' : '动画' }}</button>
        <van-popover
          v-model:show="modelPickerOpen"
          placement="bottom-start"
          teleport="body"
          :close-on-click-outside="true"
        >
          <div class="session-model-picker" role="menu" aria-label="选择答疑模型">
            <button
              v-for="model in chatModels"
              :key="model.key"
              type="button"
              role="menuitemradio"
              class="session-model-picker__option"
              :aria-checked="chosenModel?.key === model.key ? 'true' : undefined"
              :disabled="!!modelProblem(model, true)"
              @click="chooseChatModel(model)"
            >
              <span class="session-model-picker__name">
                {{ model.name }}<template v-if="model.key === defaultModel?.key">（默认）</template>
              </span>
              <small>{{ modelQuotaLabel(model) }}<template v-if="modelProblem(model, true)"> · {{ modelProblem(model, true) }}</template><template v-if="model.supports_deep_reasoning"> · 深度推理</template></small>
            </button>
            <button
              type="button"
              role="menuitemradio"
              class="session-model-picker__option"
              :aria-checked="!chosenModel ? 'true' : undefined"
              @click="chooseChatModel(null)"
            >
              <span class="session-model-picker__name">默认模型自动选择</span>
              <small>按可用额度自动路由</small>
            </button>
          </div>
          <template #reference>
            <button
              type="button"
              class="model-switcher"
              :class="{ 'model-switcher--problem': Boolean(selectedModelProblem) }"
              aria-haspopup="menu"
              :aria-expanded="modelPickerOpen"
              :disabled="sending"
              :aria-label="`答疑模型：${selectedModel?.name || '默认答疑'}（${selectedModelQuota}）`"
              :title="selectedModel ? `${selectedModel.name} · ${selectedModelQuota}${selectedModelProblem ? ` · ${selectedModelProblem}` : ''}` : '选择答疑模型'"
            >
              <svg class="model-switcher__caret" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
              <span class="model-switcher__name">{{ selectedModel?.name || '默认答疑' }}</span>
            </button>
          </template>
        </van-popover>
        <div class="study-session-heading">
          <div class="study-session-title-row">
            <span class="study-stage-chip" :data-complete="currentConversationResolved">{{ sessionStageLabel }}</span>
          </div>
        </div>
        <div class="study-session-tools">
          <div class="session-subject-control">
            <button
              type="button"
              class="ghost-button session-subject-select"
              :disabled="sending || resolveSubmitting || !chatSubjects.length"
              aria-label="当前答疑学科"
              aria-describedby="session-subject-capability"
              aria-haspopup="dialog"
              @click="openSubjectPicker"
            >
              {{ selectedSubject?.name || '选择学科' }}
            </button>
            <span id="session-subject-capability" class="session-subject-capability">
              {{ selectedSubject ? subjectCapabilityLabel(selectedSubject) : subjectUnavailableMessage }}
            </span>
            <button v-if="!chatSubjects.length && !chatSubjectsLoading" class="ghost-button" type="button" @click="loadChatSubjects()">
              刷新学科
            </button>
          </div>
          <van-popup
            :show="subjectPickerOpen"
            position="bottom"
            round
            class="subject-picker-popup"
            teleport="body"
            :style="{ maxHeight: '60%' }"
            @update:show="subjectPickerOpen = $event"
            @open="loadChatSubjects()"
          >
            <div class="subject-picker">
              <header class="subject-picker__header">
                <strong>选择学科</strong>
                <button type="button" class="icon-btn-close" aria-label="关闭学科选择" @click="subjectPickerOpen = false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
              </header>
              <div class="subject-picker__options" role="listbox" aria-label="可选学科">
                <button
                  v-for="subject in chatSubjects"
                  :key="subject.name"
                  type="button"
                  role="option"
                  class="subject-picker__option"
                  :aria-selected="selectedSubject?.name === subject.name"
                  :disabled="sending || resolveSubmitting"
                  @click="pickSubject(subject.name)"
                >
                  <span class="subject-option-copy">
                    <strong>{{ subject.name }}</strong>
                    <span>{{ subjectCapabilityLabel(subject) }}</span>
                  </span>
                </button>
                <p v-if="chatSubjectsLoading" class="subject-picker__hint" role="status">学科加载中…</p>
                <p v-else-if="!chatSubjects.length" class="subject-picker__hint" role="status">暂无可用学科</p>
              </div>
            </div>
          </van-popup>
          <van-popover
            v-model:show="sessionMenuOpen"
            placement="bottom-end"
            teleport="body"
            :close-on-click-outside="true"
          >
            <div class="session-menu" role="menu" aria-label="更多会话操作">
              <button
                type="button"
                role="menuitem"
                class="session-menu__item"
                @click="pickSessionMenuCommand('history')"
              >
                对话历史
              </button>
              <button
                type="button"
                role="menuitem"
                class="session-menu__item"
                @click="pickSessionMenuCommand('new')"
              >
                新问题
              </button>
              <button
                type="button"
                role="menuitem"
                class="session-menu__item"
                @click="pickSessionMenuCommand('notices')"
              >
                学校通知
              </button>
              <button
                type="button"
                role="menuitem"
                class="session-menu__item session-menu__item--model"
                :class="{ 'session-menu__item--problem': Boolean(selectedModelProblem) }"
                :disabled="sending"
                @click="openModelPickerFromMenu"
              >
                <span class="resolve-menu-item">
                  <span>答疑模型：{{ selectedModel?.name || '默认答疑' }}</span>
                  <small>{{ selectedModelQuota }}{{ selectedModelProblem ? ` · ${selectedModelProblem}` : ' · 点击切换' }}</small>
                </span>
              </button>
              <button
                v-if="agentRoles.length"
                type="button"
                role="menuitem"
                class="session-menu__item"
                @click="pickSessionMenuCommand('settings')"
              >
                {{ settingsOpen ? '收起引导设置' : '引导设置' }}
              </button>
              <button
                type="button"
                role="menuitem"
                class="session-menu__item"
                @click="pickSessionMenuCommand('guide')"
              >
                使用指南
              </button>
              <template v-if="showCompletionAction">
                <div class="session-menu__divider" role="separator"></div>
                <button
                  type="button"
                  role="menuitem"
                  class="session-menu__item session-menu__item--resolve"
                  @click="pickSessionMenuCommand('resolve')"
                >
                  <span class="resolve-menu-item">
                    <span>{{ currentConversationResolved ? '恢复继续思考' : '完成本次思考' }}</span>
                    <small>{{ currentConversationResolved ? '重新开启这段对话，可以继续追问' : '标记为已解决，可选写下关键思路' }}</small>
                  </span>
                </button>
              </template>
            </div>
            <template #reference>
              <button
                type="button"
                class="study-tool-button session-more-trigger"
                :disabled="sending || resolveSubmitting"
                aria-label="更多会话操作"
                aria-haspopup="menu"
                :aria-expanded="sessionMenuOpen"
              >
                <svg viewBox="0 0 16 16" aria-hidden="true">
                  <circle cx="8" cy="3" r="1.4" fill="currentColor" />
                  <circle cx="8" cy="8" r="1.4" fill="currentColor" />
                  <circle cx="8" cy="13" r="1.4" fill="currentColor" />
                </svg>
              </button>
            </template>
          </van-popover>
        </div>
      </header>

      <section
        v-if="settingsOpen"
        v-show="agentRoles.length > 0"
        id="study-session-settings"
        class="study-session-settings"
        aria-label="答疑引导设置"
      >
        <label class="study-setting-field">
          <span>引导方式（可选）</span>
          <van-radio-group v-model="form.roleId" direction="horizontal" :disabled="sending" aria-label="选择引导方式" class="chat-role-select">
            <van-radio :name="null">使用默认引导方式</van-radio>
            <van-radio v-for="role in agentRoles" :key="role.id" :name="role.id">
              <span class="chat-role-option">
                <strong>{{ role.emoji }} {{ role.display_name }}</strong>
                <span>{{ role.description }}</span>
              </span>
            </van-radio>
          </van-radio-group>
        </label>
      </section>

      <van-popup
        :show="noticesOpen"
        position="right"
        class="notices-popup"
        :style="{ width: 'min(520px, 100%)', height: '100%' }"
        teleport="body"
        @update:show="noticesOpen = $event"
      >
        <header class="notices-popup__header">
          <div>
            <h2>学校通知</h2>
            <p>只发重要的事，不打断眼前的思考。</p>
          </div>
          <button type="button" class="icon-btn-close" aria-label="关闭学校通知" @click="noticesOpen = false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
        </header>
        <div class="notices-popup__body">
          <article v-for="notice in notifications" :key="notice.id" class="notification-article">
            <h3>{{ notice.title }}</h3>
            <div class="message-body notification-body" v-html="renderRichText(notice.content)"></div>
          </article>
          <p v-if="!notifications.length">暂无新通知。</p>
        </div>
      </van-popup>

      <div class="chat-reading-area">
      <div
        ref="chatStreamRef"
        @scroll.passive="handleChatScroll"
        class="chat-stream"
        role="log"
        aria-live="off"
        aria-relevant="additions"
        :aria-busy="sending"
      >
        <section v-if="contextUnavailable" class="campus-material">原资源暂时不可用，请刷新重试或开启新会话。</section>
        <section v-else-if="material" class="campus-material">
          <template v-if="material.kind === 'question'">
            <h2>原题</h2>
            <div v-html="renderMaterialText(material.stem_md, material.images)"></div>
            <img v-for="(url,i) in pictures" :key="url" :src="url" :alt="'题图 ' + (i+1)">
            <div v-if="material.child_md" v-html="renderMaterialText(material.child_md, material.images)"></div>
            <div v-for="o in material.options" :key="o.key" v-html="renderMaterialText(o.key + '．' + o.markdown, material.images)"></div>
            <p v-if="material.attempt?.answer">我的作答　{{ material.attempt.answer }}</p>
          </template>
          <template v-else>
            <h2>{{ material.title }}</h2>
            <p>{{ material.principle }}</p>
            <span v-for="(value,key) in material.parameters" :key="key">{{ key }} = {{ value }}　</span>
            <p v-if="material.quiz">{{ material.quiz.question_title }}　我的作答　{{ material.quiz.student_answer }}</p>
          </template>
        </section>
        <section v-if="!messages.length && !material && !contextUnavailable" class="chat-empty-state" aria-labelledby="chat-empty-title">
          <div class="chat-empty-copy">
            <h2 id="chat-empty-title">把问题一步步想清楚</h2>
          </div>
        </section>
        <div v-for="(item, index) in messages" :key="index" :class="['message-row', item.role]">
          <Transition name="msg-appear" appear>
            <article
              :class="['bubble', item.role]"
              :aria-label="item.role === 'user' ? '你的消息' : '学习助手回复'"
            >
            <details v-if="item.role === 'assistant' && item.deep_reasoning" class="reasoning-progress">
              <summary>{{ item.reasoning_finished ? '深度推理已完成' : '深度推理进行中' }} · {{ item.reasoning_elapsed || 0 }} 秒</summary>
              <div class="reasoning-progress__body">
                <p v-if="item.learning_summary">{{ item.learning_summary }}</p>
                <p>{{ item.reasoning_progress || '等待模型分析题目，复杂问题可能需要更长时间。' }}</p>
                <p>这里显示分析进度；学习思路会在导师回复中呈现，最后一步仍由你完成。</p>
              </div>
            </details>
            <div
              v-if="item.attachment?.content_type.startsWith('image/')"
              class="recommendation-card__images"
            >
              <a
                class="recommendation-image"
                :href="messageAttachmentSrc(item.attachment) || undefined"
                target="_blank"
                rel="noreferrer"
                @click.prevent="openMessageAttachment(item.attachment)"
              >
                <img
                  v-if="messageAttachmentSrc(item.attachment)"
                  :src="messageAttachmentSrc(item.attachment)"
                  :alt="item.attachment.filename"
                  @error="markAssetFailed(item.attachment)"
                  loading="lazy"
                />
                <span v-else>{{ assetFailed(item.attachment) ? '图片加载失败' : '图片加载中...' }}</span>
                <span>{{ item.attachment.filename }}</span>
              </a>
              <button v-if="assetFailed(item.attachment)" type="button" class="ghost-button" @click="retryMessageAttachment(item.attachment)">重试加载题图</button>
            </div>
            <p v-if="item.error" class="chat-error" role="alert">{{ item.error }}</p>
            <div
              v-if="item.role === 'assistant' && item.pending_reply && !item.content"
              class="assistant-loading"
              role="status"
              aria-label="正在准备回复"
            >
              <span v-for="i in 9" :key="i" class="assistant-loading__dot"></span>
            </div>
            <div class="message-body" :id="item.id ? 'msg-'+item.id : undefined" :data-hint-id="item.hint_id || undefined" v-html="renderMessageBody(item.content, item.assets || [])"></div>
            <PhysicsLinks v-if="form.subject==='物理' && item.role==='assistant' && item.physics_resources && item.id && currentConversationId && !contextUnavailable && !currentConversationArchived" :key="item.id" :message="item.id" :conversation="currentConversationId" :scroll="scrollPosition" />
            <p
              v-if="messageDeliveryLabel(item)"
              :class="item.delivery_status === 'failed' ? 'chat-error' : 'composer-helper'"
              :role="item.delivery_status === 'failed' ? 'alert' : 'status'"
            >{{ messageDeliveryLabel(item) }}</p>
            </article>
          </Transition>
          <button
            v-if="item === stoppedQuestion?.bubble && index === messages.length - 1 && !composerLocked"
            type="button"
            class="ghost-button"
            :disabled="sending"
            aria-label="编辑已停止的问题"
            @click="editStoppedQuestion(item)"
          >编辑</button>
          <div
            v-if="canShowSuggestedReplies(index, item)"
            class="suggested-replies"
            aria-label="可选回复"
          >
            <button
              v-for="reply in normalizeSuggestedReplies(item.suggested_replies)"
              :key="reply"
              type="button"
              class="suggested-reply-chip"
              :disabled="sending"
              @click="sendSuggestedReply(reply)"
            >
              <svg class="suggested-reply-chip__icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5" /><path d="M5 19.5h14" /></svg>
              <span class="suggested-reply-chip__text">{{ reply }}</span>
            </button>
          </div>
        </div>
      </div>

      <button v-if="!followLatest" type="button" class="chat-return-latest" aria-label="回到最新回复" title="回到最新回复" @click="returnToLatest"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 4v16m-6-6 6 6 6-6" /></svg></button>
      </div>
      <div :class="['chat-composer', {
        'chat-composer--centered': composerCentered,
        'chat-composer--focused': composerFocused,
      }]" ref="composerRef">
        <input ref="fileInputRef" type="file" style="display: none" @change="handleImageSelection" />
        <input
          ref="cameraInputRef"
          type="file"
          accept="image/*"
          capture="environment"
          style="display: none"
          @change="handleImageSelection"
        />
        <input
          ref="galleryInputRef"
          type="file"
          accept="image/*"
          style="display: none"
          @change="handleImageSelection"
        />
        <div class="composer-pill">
          <div v-if="pendingImagePreviewUrl" class="composer-attachment-preview">
            <button
              type="button"
              class="ghost-button composer-image-thumbnail"
              aria-label="预览待发送题图"
              :title="pendingImageFile?.name"
              @click="openMessageAttachment({
                attachment_id: 'composer-image',
                filename: pendingImageFile?.name || '待发送图片',
                content_type: pendingImageFile?.type || 'image/*',
                url: pendingImagePreviewUrl,
              })"
            >
              <img :src="pendingImagePreviewUrl" alt="" />
            </button>
            <button
              type="button"
              class="ghost-button"
              aria-label="裁剪待发送题图"
              :disabled="sending || composerLocked || !pendingImageFile"
              @click="pendingImageFile && openCropDialog(pendingImageFile)"
            >裁剪</button>
            <button type="button" class="ghost-button" aria-label="移除待发送题图" :disabled="sending || composerLocked" @click="removePendingImage">移除</button>
          </div>
          <div v-else-if="draftImageStatus === 'loading'" class="stream-hint" role="status">正在恢复草稿题图…</div>
          <div v-else-if="draftImageStatus === 'missing'" class="stream-hint" role="status">
            原题图未能恢复，请重新选图。
            <button type="button" class="ghost-button" :disabled="composerLocked" @click="fileInputRef?.click()">重新选图</button>
            <button type="button" class="ghost-button" :disabled="composerLocked" @click="removePendingImage">移除原题图</button>
          </div>
          <div class="input-shell">
            <van-popover
              v-model:show="attachmentSheetOpen"
              placement="top-start"
              teleport="body"
              :close-on-click-outside="true"
            >
              <div class="session-menu attachment-menu" role="menu" aria-label="添加题图">
                <button
                  v-for="action in attachmentActions"
                  :key="action.key"
                  type="button"
                  role="menuitem"
                  class="session-menu__item attachment-menu__item"
                  @click="pickAttachmentAction(action)"
                >
                  <svg v-if="action.key === 'camera'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8.5h3l1.5-2h6L16 8.5h4v11H4z" /><circle cx="12" cy="13.5" r="3.2" /></svg>
                  <svg v-else-if="action.key === 'file'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4" /></svg>
                  <svg v-else-if="action.key === 'gallery'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5" width="17" height="14" rx="2" /><circle cx="9" cy="10" r="1.6" /><path d="M4 17l5-5 4 4 3-3 4 4" /></svg>
                  <svg v-else viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 3v7a3 3 0 0 0 3 3h7" /><path d="M14 10l3 3-3 3" /><circle cx="7" cy="18" r="2.4" /></svg>
                  {{ action.name }}
                </button>
              </div>
              <template #reference>
                <button
                  type="button"
                  class="input-plus"
                  :disabled="sending || composerLocked"
                  aria-label="添加题图"
                  title="添加题图"
                  aria-haspopup="menu"
                  :aria-expanded="attachmentSheetOpen"
                >
                  <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
                </button>
              </template>
            </van-popover>
            <div class="input-body">
              <textarea
                ref="messageInputRef"
                v-model="form.message"
                class="chat-message-input chat-message-input--vant"
                :disabled="sending || composerLocked"
                rows="1"
                maxlength="6000"
                :placeholder="composerLockMessage || '把题目一步步想清楚'"
                aria-label="输入你的问题或当前思路"
                @focus="handleComposerFocus"
                @blur="handleComposerBlur"
                @input="autoGrowComposerInput"
                @compositionstart="composerComposing = true"
                @compositionend="composerComposing = false"
                @change="composerComposing = false"
                @keydown.enter.exact.prevent="canRetryQuestion ? retryFailedQuestion() : sendMessage()"
              ></textarea>
            </div>
            <FormulaEditor
              ref="formulaEditorRef"
              :key="buildDraftStorageKey()"
              v-model="form.message"
              :disabled="sending || composerLocked"
              :composer-composing="composerComposing"
              :get-composer-selection="getComposerSelection"
              @finished="restoreComposerSelection"
            >
              <template #trigger>
                <button type="button" class="reason-toggle" :class="{ 'reason-toggle--active': form.deepReasoning }" :disabled="sending || composerLocked || composerComposing"
                  aria-label="公式编辑" title="公式编辑" @mousedown.prevent @click="openFormulaEditor()">
                  <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5.5h16M7 5.5 12 12l-5 6.5M13.5 12l4 6.5M11 5.5 8.5 8.5" /></svg>
                </button>
              </template>
            </FormulaEditor>
            <button
              type="button"
              class="reason-toggle"
              :class="{ 'reason-toggle--active': form.deepReasoning }"
              :disabled="sending || composerLocked || !canUseDeepReasoning"
              role="switch"
              :aria-checked="form.deepReasoning"
              :aria-label="`深度推理${form.deepReasoning ? '：开' : '：关'}${canUseDeepReasoning ? '' : '（当前模型不支持）'}`"
              :title="canUseDeepReasoning ? (form.deepReasoning ? '深度推理：开，复杂题更深入，等待更久' : '深度推理：关') : (selectedModel?.reasoning_defaults_to_low ? '未勾选用低档' : '当前模型不支持')"
              @click="form.deepReasoning = !form.deepReasoning"
            >
              <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.5 2.8a3 3 0 0 0-3 3 3 3 0 0 0-1.6 5.3A3 3 0 0 0 6.6 16a3 3 0 0 0 2.9 2.7V2.8z" /><path d="M14.5 2.8a3 3 0 0 1 3 3 3 3 0 0 1 1.6 5.3A3 3 0 0 1 17.4 16a3 3 0 0 1-2.9 2.7V2.8z" /><path d="M9.5 8.6c-1.1 0-1.9.9-1.9 2M14.5 8.6c1.1 0 1.9.9 1.9 2" /><path d="M12 5.4v11.8" /></svg>
              <span class="reason-toggle__text">深度推理</span>
            </button>
            <button v-if="sending" type="button" class="hero-send hero-send--stop" :disabled="stopping" aria-label="停止生成" title="停止生成" @click="stopStreaming">
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1" fill="currentColor" /></svg>
            </button>
            <button v-else type="button" class="hero-send"
              :disabled="(!canSend || matchesSubmittedDraft) && !canRetryQuestion"
              :aria-label="canRetryQuestion ? '重试本次答疑' : (matchesSubmittedDraft ? '原稿已提交' : '发送')"
              :title="canRetryQuestion ? '重试本次答疑' : (matchesSubmittedDraft ? '请先查看学习记录，或修改草稿后发送新问题。' : '发送')"
              @click="canRetryQuestion ? retryFailedQuestion() : sendMessage()"
            >
              <svg v-if="canRetryQuestion" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-3-6.7M18 2.5l.9 3.4-3.4.9" /></svg>
              <svg v-else viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7" /></svg>
            </button>
          </div>
        </div>
      </div>
        <p class="sr-only" role="status" aria-atomic="true">
          {{ selectedModel?.name }}，{{ selectedModelQuota }}{{ selectedModelProblem ? `，${selectedModelProblem}` : '' }}
        </p>
        <p class="sr-only" aria-live="polite" aria-atomic="true">{{ screenReaderAnnouncement }}</p>
      <footer class="study-bottom-meta" aria-label="系统信息与仓库共创入口">
        <span class="study-bottom-meta__info">
          {{ selectedSubject ? `${selectedSubject.name} · ${subjectCapabilityLabel(selectedSubject)}` : 'StudyAgent' }} · 仅作思路引导
        </span>
        <GitHubRepoText tone="light" />
      </footer>

      <section v-if="SHOW_RECOMMENDATION_PANEL" class="recommendation-panel">
        <div class="panel-header panel-header--stack">
          <div>
            <p class="eyebrow">Practice Picks</p>
            <h2>推荐练习</h2>
            <p class="panel-subcopy">
              推荐题图片会保留在卡片中；带入聊天时仍只会自动带入题干文字，不会自动进入聊天理解。
            </p>
          </div>
          <div class="recommendation-controls">
            <div class="row-actions">
              <button
                :class="recommendationMode === 'context' ? 'primary-button' : 'ghost-button'"
                :disabled="recommendationLoading"
                @click="changeRecommendationMode('context')"
              >
                按当前问答上下文
              </button>
              <button
                :class="recommendationMode === 'keyword' ? 'primary-button' : 'ghost-button'"
                :disabled="recommendationLoading"
                @click="changeRecommendationMode('keyword')"
              >
                按关键词
              </button>
            </div>
            <van-field
              v-if="recommendationMode === 'keyword'"
              v-model="recommendationKeyword"
              :disabled="recommendationLoading"
              maxlength="500"
              placeholder="输入知识点、题型或章节关键词，例如：牛顿第二定律 受力分析"
              aria-label="推荐关键词"
              class="recommendation-keyword-field"
            />
            <p v-else class="panel-subcopy">
              将根据当前会话主题与最近提问，从题库里匹配相近题目。
            </p>
          </div>
          <div class="row-actions">
            <div class="row-actions">
              <button
                v-for="item in recommendationDifficultyOptions"
                :key="item.value"
                class="ghost-button"
                :disabled="recommendationLoading || recommendationDifficulty === item.value"
                @click="switchRecommendationDifficulty(item.value)"
              >
                {{ item.label }}
              </button>
            </div>
            <button
              class="primary-button"
              :disabled="recommendationLoading || !canRequestRecommendations"
              @click="refreshRecommendations"
            >
              {{ recommendationLoading ? '推荐中...' : '获取推荐题' }}
            </button>
            <button
              class="ghost-button"
              :disabled="recommendationLoading || !recommendationSeedMode"
              @click="rotateRecommendations"
            >
              换一批
            </button>
          </div>
        </div>

        <p v-if="recommendationSeed" class="recommendation-seed">
          当前推荐依据：{{ recommendationModeLabel(recommendationSeedMode || recommendationMode) }} / {{ recommendationSeed }}
        </p>
        <p v-if="recommendationError" class="recommendation-state recommendation-state--error">
          {{ recommendationError }}
        </p>
        <p v-else-if="recommendationLoading" class="recommendation-state">正在匹配相似练习题...</p>
        <p v-else-if="!hasRecommendations" class="recommendation-state">
          请选择推荐方式后手动获取推荐题；系统不会再自动生成推荐结果。
        </p>

        <div v-if="hasRecommendations" class="recommendation-grid">
          <article
            v-for="item in visibleRecommendations"
            :key="item.chunk_id"
            class="recommendation-card"
          >
            <div class="recommendation-card__head">
              <div>
                <p class="recommendation-card__eyebrow">{{ recommendationTitle(item) }}</p>
                <h3>{{ item.document_filename || '题库资料' }}</h3>
              </div>
              <button class="ghost-button" @click="applyRecommendationToInput(item)">带入输入框</button>
            </div>

            <div class="detail-chip-group">
              <span
                v-for="meta in recommendationMeta(item)"
                :key="`${item.chunk_id}-${meta}`"
                class="detail-chip"
              >
                {{ meta }}
              </span>
              <span v-if="item.contains_images" class="detail-chip">题图 {{ item.image_count }} 张</span>
            </div>

            <div class="recommendation-card__question message-body" v-html="renderMessageBody(item.question_text, item.assets)"></div>

            <div v-if="imageAssets(item).length" class="recommendation-card__images">
              <a
                v-for="asset in imageAssets(item)"
                :key="asset.asset_id"
                class="recommendation-image"
                :href="assetUrl(asset) || undefined"
                target="_blank"
                rel="noreferrer"
                @click.prevent="openAsset(asset)"
              >
                <img v-if="assetUrl(asset)" :src="assetUrl(asset)" :alt="asset.title || asset.filename" loading="lazy" />
                <span v-else>图片加载中...</span>
                <span>{{ asset.title || asset.filename }}</span>
              </a>
            </div>

            <div v-if="otherAssets(item).length" class="recommendation-card__assets">
              <a
                v-for="asset in otherAssets(item)"
                :key="asset.asset_id"
                :href="assetUrl(asset) || undefined"
                target="_blank"
                rel="noreferrer"
                @click.prevent="openAsset(asset)"
              >
                附件：{{ asset.title || asset.filename }}
              </a>
            </div>
          </article>
        </div>
      </section>
    </section>

    <van-popup
      :show="historyOpen"
      position="left"
      class="study-history-drawer"
      :style="{ width: '360px', height: '100%' }"
      teleport="body"
      @update:show="historyOpen = $event"
    >
      <div class="history-drawer-content">
        <div class="history-drawer-actions" role="group" aria-label="学习记录操作">
          <button
            type="button"
            class="primary-button"
            :disabled="sending || activeConversationLimitReached"
            :title="activeConversationLimitReached ? '请先归档或删除一个旧对话，再新建' : '新建对话'"
            @click="startNewConversation()"
          >新建对话</button>
          <button type="button" class="icon-btn-refresh" aria-label="刷新学习记录" title="刷新" @click="loadConversations"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg></button>
          <span class="history-actions-spacer" aria-hidden="true"></span>
          <button type="button" class="icon-btn-close" aria-label="关闭对话历史" @click="historyOpen = false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
        </div>
        <div class="history-tabs" role="tablist" aria-label="学习记录筛选">
          <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': !showArchived }" :aria-selected="!showArchived" @click="showArchived = false">历史对话</button>
          <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': showArchived }" :aria-selected="showArchived" @click="showArchived = true">已归档</button>
          <span class="history-tab__ink" aria-hidden="true"></span>
        </div>
        <RouterLink :to="`${accountPath}/growth`" class="incentive-summary-card" @click="historyOpen = false">
          <div class="incentive-cell">
            <div class="incentive-ring-wrap">
              <svg class="incentive-ring" viewBox="0 0 44 44" role="img" :aria-label="`成长积分 ${incentiveSummary.total_points}，升到下一级还差 ${incentiveSummary.next_level_points ?? 0} 分`">
                <circle class="incentive-ring__track" cx="22" cy="22" r="19"/>
                <circle
                  class="incentive-ring__value"
                  cx="22" cy="22" r="19"
                  :stroke-dasharray="`${2 * Math.PI * 19}`"
                  :stroke-dashoffset="ringDashOffset(growthProgress.points)"
                />
              </svg>
              <div class="incentive-cell__num">{{ incentiveSummary.total_points }}</div>
            </div>
            <div class="incentive-cell__label">成长积分</div>
          </div>
          <div class="incentive-cell">
            <div class="incentive-ring-wrap">
              <svg class="incentive-ring" viewBox="0 0 44 44" role="img" :aria-label="`等级 L${incentiveSummary.level}`">
                <circle class="incentive-ring__track" cx="22" cy="22" r="19"/>
                <circle
                  class="incentive-ring__value"
                  cx="22" cy="22" r="19"
                  :stroke-dasharray="`${2 * Math.PI * 19}`"
                  :stroke-dashoffset="ringDashOffset(growthProgress.level)"
                />
              </svg>
              <div class="incentive-cell__num">L{{ incentiveSummary.level }}</div>
            </div>
            <div class="incentive-cell__label">等级</div>
          </div>
          <div class="incentive-cell">
            <div class="incentive-ring-wrap">
              <svg class="incentive-ring" viewBox="0 0 44 44" role="img" :aria-label="`连续学习 ${incentiveSummary.current_streak_days} 天`">
                <circle class="incentive-ring__track" cx="22" cy="22" r="19"/>
                <circle
                  class="incentive-ring__value"
                  cx="22" cy="22" r="19"
                  :stroke-dasharray="`${2 * Math.PI * 19}`"
                  :stroke-dashoffset="ringDashOffset(growthProgress.streak)"
                />
              </svg>
              <div class="incentive-cell__num">{{ incentiveSummary.current_streak_days }}</div>
            </div>
            <div class="incentive-cell__label">连续学习（天）</div>
          </div>
        </RouterLink>
        <div v-if="!visibleConversations.length" class="history-empty-state">
          <strong>{{ showArchived ? '还没有归档对话' : '还没有历史对话' }}</strong>
          <span>{{ showArchived ? '归档的对话会保留在这里，可随时查看和恢复。' : '发送问题后会保留思考过程，也可在已归档中查看旧对话。' }}</span>
        </div>
        <div v-else class="conversation-list">
          <article
            v-for="item in visibleConversations"
            :key="item.id"
            class="conversation-card conversation-card--compact"
          >
            <button class="conversation-card__open" :disabled="sending" @click="openConversation(item.id)">
              <strong class="conversation-card__topic">{{ conversationTopic(item) }}</strong>
              <span class="conversation-card__meta">{{ item.subject }} · {{ stageLabel(item.guidance_stage) }}</span>
              <span>{{ item.resolved ? '已解决' : '继续思考' }}</span>
            </button>
            <div class="row-actions conversation-card__actions">
              <button type="button" class="card-action-btn" :disabled="sending || archivingConversationIds.has(item.id) || deletingConversationIds.has(item.id)" :aria-label="`${item.is_archived ? '恢复对话' : '归档对话'}：${conversationTopic(item)}`" :title="item.is_archived ? '恢复' : '归档'" @click="toggleConversationArchive(item)">
                <svg v-if="!item.is_archived" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="7" width="20" height="14" rx="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/></svg>
                <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg>
              </button>
              <button type="button" class="card-action-btn" :class="{ 'card-action-btn--active': item.is_pinned }" :disabled="pinningConversationIds.has(item.id)" :aria-pressed="item.is_pinned" :aria-label="`${item.is_pinned ? '取消置顶' : '置顶对话'}：${conversationTopic(item)}`" :title="item.is_pinned ? '取消置顶' : '置顶'" @click="toggleConversationPin(item)">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>
              </button>
              <button
                type="button"
                class="card-action-btn card-action-btn--danger"
                :disabled="sending || deletingConversationIds.has(item.id)"
                :aria-label="`${deletingConversationIds.has(item.id) ? '正在删除' : '删除对话'}：${conversationTopic(item)}`"
                title="删除"
                @click="deleteConversation(item)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M10 11v6M14 11v6"/></svg>
              </button>
            </div>
          </article>
        </div>
      </div>
    </van-popup>

    <van-dialog
      :show="editQuestionOpen"
      title="编辑问题"
      class="edit-question-dialog"
      :show-confirm-button="false"
      :show-cancel-button="false"
      teleport="body"
      @update:show="editQuestionOpen = $event"
      @opened="editQuestionInput?.focus()"
    >
      <div class="edit-question-dialog__body">
        <textarea
          ref="editQuestionInput"
          v-model="editedQuestionText"
          rows="4"
          maxlength="6000"
          aria-label="修改问题内容"
          class="edit-question-dialog__textarea"
        ></textarea>
      </div>
      <p v-if="stoppedQuestion?.bubble.attachment" class="composer-helper">重新发送时会保留原题图。</p>
      <div class="edit-question-dialog__footer">
        <button type="button" class="ghost-button" @click="editQuestionOpen = false">取消</button>
        <button type="button" class="primary-button" :disabled="!canResendEditedQuestion" @click="resendEditedQuestion">重新发送</button>
      </div>
    </van-dialog>

    <van-dialog
      :show="resolveDialogVisible"
      class="resolve-dialog"
      title="完成本次思考"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="true"
      teleport="body"
      @update:show="resolveDialogVisible = $event"
      @closed="resetResolveDialog"
    >
      <div class="resolve-dialog__content">
        <p>完成后，这段对话会标记为已解决，仍可在学习记录中查看。想继续追问时，从「更多」选择「恢复继续思考」。</p>
        <label for="resolve-reflection">关键思路（可选）</label>
        <van-field
          id="resolve-reflection"
          v-model="resolveReflection"
          type="textarea"
          rows="5"
          maxlength="500"
          show-word-limit
          autosize
          :disabled="resolveSubmitting"
          placeholder="例如：我先确定受力方向，再利用平衡条件判断……"
          aria-label="本次思考的关键思路"
          class="resolve-reflection-field"
        />
        <p
          class="resolve-dialog__hint"
          :class="{ 'resolve-dialog__hint--warning': resolveReflectionLength > 0 && !canSubmitReflection }"
          aria-live="polite"
        >
          {{ resolveReflectionHint }}
        </p>
      </div>
      <div class="resolve-dialog__actions">
        <button type="button" class="ghost-button" :disabled="resolveSubmitting" @click="resetResolveDialog">
          取消
        </button>
        <button
          type="button"
          class="ghost-button"
          :disabled="resolveSubmitting || !canSkipReflection"
          @click="completeConversation(true)"
        >
          跳过反思并完成
        </button>
        <button
          type="button"
          class="primary-button"
          :disabled="resolveSubmitting || !canSubmitReflection"
          @click="completeConversation(false)"
        >
          {{ resolveSubmitting ? '正在保存...' : '提交反思并完成' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog
      :show="cropDialogVisible"
      class="image-crop-dialog"
      title="框选有效题目范围"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="true"
      teleport="body"
      @update:show="cropDialogVisible = $event"
      @closed="handleCropDialogClosed"
    >
      <div class="image-cropper">
        <div class="image-cropper__toolbar">
          <div class="image-cropper__meta">
            <span v-if="cropNaturalDimensions">
              已选范围：<strong>{{ cropNaturalDimensions.width }} × {{ cropNaturalDimensions.height }} px</strong>
            </span>
            <span v-else>正在加载图片…</span>
            <span v-if="cropRotation !== 0" class="image-cropper__badge">已旋转 {{ cropRotation }}°</span>
          </div>
          <div class="image-cropper__tools">
            <button
              type="button"
              class="ghost-button image-cropper__tool-btn"
              :disabled="cropApplying || cropRotating || !cropSourceUrl"
              @click="rotateCropImage"
            >
              {{ cropRotating ? '旋转中...' : '旋转 90°' }}
            </button>
            <button
              type="button"
              class="ghost-button image-cropper__tool-btn"
              :disabled="cropApplying || cropRotating || !cropImageReady"
              @click="resetCropSelection"
            >
              重置选区
            </button>
          </div>
        </div>
        <div class="image-cropper__viewport">
          <div
            ref="cropStageRef"
            class="image-cropper__stage"
            :class="{ 'image-cropper__stage--dragging': cropDragging }"
            @pointerdown="startCropDraw"
            @pointermove="updateCropSelection"
            @pointerup="endCropInteraction"
            @pointercancel="endCropInteraction"
          >
            <img
              v-if="cropDisplayUrl"
              :key="`${cropSourceUrl}-${cropRotation}`"
              ref="cropImageRef"
              :src="cropDisplayUrl"
              alt="待裁剪题目图片"
              draggable="false"
              @load="initializeCropSelection"
            />
            <div v-if="cropDisplayUrl && cropImageReady" class="image-cropper__mask" aria-hidden="true">
              <div class="image-cropper__mask-window" :style="cropSelectionStyle()"></div>
            </div>
            <div
              v-if="cropDisplayUrl && cropImageReady"
              class="image-cropper__selection"
              :style="cropSelectionStyle()"
              @pointerdown="startCropMove"
            >
              <span class="image-cropper__grid" aria-hidden="true"></span>
              <button
                v-for="handle in CROP_HANDLES"
                :key="handle.id"
                type="button"
                class="image-cropper__handle"
                :class="`image-cropper__handle--${handle.id}`"
                :data-crop-handle="handle.id"
                :aria-label="handle.label"
                @pointerdown="startCropResize($event, handle.id)"
              ></button>
            </div>
          </div>
        </div>
        <p class="image-cropper__hint">
          拖动四角或四边调整题目范围，拖动框内可平移，或在空白处重新框选；也可直接点击「使用原图」。
        </p>
      </div>
      <div class="image-crop-dialog__footer">
        <button type="button" class="ghost-button" :disabled="cropApplying || cropRotating" @click="cancelCropDialog">取消</button>
        <button type="button" class="ghost-button" :disabled="cropApplying || cropRotating || !cropSourceFile" @click="useOriginalCropSource">使用原图</button>
        <button type="button" class="primary-button" :disabled="cropApplying || cropRotating || !cropImageReady" @click="applyImageCrop">
          {{ cropApplying ? '裁剪中...' : '确认裁剪' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog
      :show="activeReplyDialog"
      title="上一条回答仍在生成"
      class="active-reply-dialog"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="true"
      teleport="body"
      @update:show="activeReplyDialog = $event"
      @close="closeActiveReplyPreview"
    >
      <div class="active-reply-dialog__body">
        <p>这次的问题已保留为草稿。</p>
        <p v-if="activeReply.error" role="alert">{{ activeReply.error }}</p>
        <div
          v-if="activeReply.content"
          class="message-body active-reply-preview"
          v-html="renderMessageBody(activeReply.content, activeReply.assets)"
        ></div>
        <p v-else-if="activeReply.viewing && !activeReply.error" role="status">正在续接上一条回答…</p>
      </div>
      <div class="active-reply-dialog__footer">
        <button type="button" class="ghost-button" :disabled="activeReply.stopping" @click="activeReplyDialog = false">返回草稿</button>
        <button v-if="!activeReply.finished" type="button" class="ghost-button" :disabled="activeReply.stopping || (activeReply.viewing && !activeReply.error)" @click="viewActiveReply">继续查看</button>
        <button type="button" class="primary-button" :disabled="activeReply.stopping" @click="stopActiveReplyAndSend">
          {{ activeReply.stopping ? '正在停止…' : activeReply.finished ? '发送草稿' : '停止后发送' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog
      :show="chatBanDialogVisible"
      title="问答权限已封禁"
      class="chat-ban-dialog"
      :show-confirm-button="false"
      :show-cancel-button="false"
      :close-on-click-overlay="true"
      teleport="body"
      @update:show="chatBanDialogVisible = $event"
    >
      <div class="chat-ban-dialog__body">
        <p style="white-space: pre-line; line-height: 1.8; overflow-wrap: anywhere">{{ chatBanDialogMessage }}</p>
      </div>
      <div class="chat-ban-dialog__footer">
        <button type="button" class="ghost-button" @click="openChatBanAppeal">意见反馈/申诉</button>
        <button type="button" class="primary-button" @click="chatBanDialogVisible = false">我知道了</button>
      </div>
    </van-dialog>

    <van-dialog
      :show="imagePreviewVisible"
      class="chat-image-dialog"
      title="查看完整题图"
      :show-confirm-button="false"
      :show-cancel-button="false"
      teleport="body"
      @update:show="imagePreviewVisible = $event"
      @closed="previewAttachment = null"
    >
      <div class="chat-image-dialog__body">
        <div class="row-actions">
          <button class="ghost-button" @click="imagePreviewZoom = Math.min(4, imagePreviewZoom + 0.5)">放大</button>
          <button class="ghost-button" @click="imagePreviewZoom = Math.max(1, imagePreviewZoom - 0.5)">缩小</button>
        </div>
        <div class="chat-image-preview">
          <img v-if="imagePreviewUrl && !imagePreviewError" :src="imagePreviewUrl" :alt="previewAttachment?.filename || '题图'" :style="{ width: imagePreviewZoom === 1 ? 'auto' : `${imagePreviewZoom * 100}%`, maxWidth: imagePreviewZoom === 1 ? '100%' : 'none', maxHeight: imagePreviewZoom === 1 ? '50vh' : 'none', marginInline: 'auto' }" @error="imagePreviewError = '图片加载失败，请重试'" />
          <p v-else>{{ imagePreviewError || '图片加载中...' }}</p>
        </div>
        <button v-if="imagePreviewError" class="ghost-button" @click="openMessageAttachment(previewAttachment)">重试加载</button>
      </div>
      <div class="chat-image-dialog__footer"><button type="button" class="icon-btn-close" aria-label="关闭题图" @click="imagePreviewVisible = false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
    </van-dialog>
  </section>
</template>

<style scoped>
.campus-material {margin:0 auto 18px;max-width:54rem;width:100%;padding:16px 20px;box-sizing:border-box;border-left:4px solid #19766f;background:#eef8f7;color:#12383b;border-radius:10px;overflow-wrap:anywhere;line-height:1.75}
.campus-material h2 {font-size:1.1rem;margin:0 0 8px}
.campus-material img {max-width:100%;max-height:44vh;object-fit:contain}
.campus-return {min-width:44px;min-height:44px}

/* 「答疑模型」展开面板：嵌在菜单内，选中项墨点标记 */
/* 左上角模型选择弹层：与弹出菜单同一套设计语言
   （浮层 16px 圆角投影、项 10px 圆角、选中墨点、说明弱化灰） */
.session-model-picker {
  display: grid;
  gap: 2px;
  min-width: 220px;
  padding: 8px;
}

.session-model-picker__option {
  display: grid;
  gap: 2px;
  width: 100%;
  min-height: 46px;
  padding: 9px 14px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  font-size: 14px;
  color: #2b2b2b;
  cursor: pointer;
  transition: background 0.15s ease;
}

.session-model-picker__option:hover {
  background: #f0f0f0;
}

.session-model-picker__option:active {
  background: #e8e8e8;
}

.session-model-picker__option:disabled {
  color: #b3b3b3;
  cursor: not-allowed;
}

.session-model-picker__option small {
  color: #9a9a9a;
  font-size: 12px;
}

.session-model-picker__name {
  display: flex;
  align-items: center;
  font-weight: 500;
}

/* 选中项：名字前墨点（灰阶、像素语言） */
.session-model-picker__option[aria-checked="true"] .session-model-picker__name::before {
  content: "";
  flex: 0 0 auto;
  width: 6px;
  height: 6px;
  margin-right: 7px;
  background: #1a1a1a;
}

.session-model-picker__option[aria-checked="true"] {
  background: #ededed;
  font-weight: 600;
}

/* 弹出菜单浮层（Popover teleport 到 body，须全局覆盖）：
   大圆角 + 悬浮投影，替换 vant 默认轻投影方角 */
body > .van-popover.van-popover {
  border-radius: 16px;
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.14), 0 4px 12px rgba(0, 0, 0, 0.08);
  overflow: hidden;
}

.session-menu {
  min-width: 240px;
  padding: 8px;
  border-radius: 16px;
  overflow: hidden;
}

.session-menu__item {
  display: block;
  width: 100%;
  min-height: 44px;
  padding: 10px 14px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  font-size: 14px;
  font-weight: 500;
  color: #2b2b2b;
  cursor: pointer;
  transition: background 0.15s ease;
}

/* 添加题图弹出菜单：条目图标横排（图标 16px 墨灰，文字同 session-menu） */
.attachment-menu {
  min-width: 168px;
}

.attachment-menu__item {
  display: flex;
  align-items: center;
  gap: 10px;
}

.attachment-menu__item svg {
  flex: 0 0 auto;
  color: #565656;
}

.session-menu__item:hover {
  background: #f0f0f0;
}

.session-menu__item:active {
  background: #e8e8e8;
}

.session-menu__item small,
.session-menu__item--resolve small,
.session-menu__item--model small {
  display: block;
  margin-top: 2px;
  color: #9a9a9a;
  font-size: 12px;
  font-weight: 400;
}

.session-menu__item--problem span:first-child {
  color: #b42318;
}

.session-menu__divider {
  height: 1px;
  margin: 7px 10px;
  background: #ececec;
}

/* 「完成本次思考」主操作：墨色胶囊反白，区隔于普通项 */
.session-menu__item--resolve {
  background: #1a1a1a;
  color: #ffffff;
}

.session-menu__item--resolve:hover {
  background: #333333;
}

.session-menu__item--resolve small {
  color: rgba(255, 255, 255, 0.62);
}

/* 弹出浮层本体：大圆角 + 悬浮投影（全局样式表已覆盖，此处保留占位说明） */

.session-menu__item--resolve .resolve-menu-item {
  display: block;
}

.resolve-menu-item {
  display: block;
}

.subject-picker {
  display: flex;
  flex-direction: column;
  max-height: 56vh;
}

.subject-picker__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
}

.subject-picker__options {
  flex: 1;
  overflow-y: auto;
  padding: 0 8px 12px;
}

.subject-picker__option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-height: 52px;
  padding: 8px 12px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.subject-picker__option[aria-selected='true'] {
  position: relative;
  background: #ffffff;
  box-shadow: 0 1px 4px rgba(24, 33, 47, 0.08);
}

/* 左侧短竖线指示选中 */
.subject-picker__option[aria-selected='true']::before {
  content: "";
  position: absolute;
  left: 0;
  top: 10px;
  bottom: 10px;
  width: 3px;
  border-radius: 3px;
  background: var(--ink);
}

.subject-picker__option:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.subject-picker__hint {
  padding: 12px;
  color: var(--muted, #909399);
  font-size: 13px;
  text-align: center;
}

.notices-popup__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 24px 20px 0;
}

.notices-popup__header > div {
  display: grid;
  gap: 6px;
}

.notices-popup__header h2 {
  margin: 0;
  color: var(--ink);
  font-size: 22px;
}

.notices-popup__header p {
  margin: 0;
  color: var(--muted);
  line-height: 1.5;
  font-size: 0.86rem;
}

.notices-popup__body {
  height: calc(100% - 92px);
  overflow-y: auto;
  padding: 20px 20px 24px;
  box-sizing: border-box;
  display: grid;
  gap: 14px;
  align-content: start;
}

.chat-model-dialog,
.edit-question-dialog,
.resolve-dialog,
.image-crop-dialog,
.active-reply-dialog,
.chat-ban-dialog,
.chat-image-dialog {
  width: min(94vw, 560px);
}

.image-crop-dialog {
  width: min(94vw, 860px);
}

.chat-model-dialog {
  width: min(460px, calc(100vw - 32px));
}

.active-reply-dialog {
  width: min(620px, 94vw);
}

.chat-ban-dialog {
  width: min(460px, 92vw);
}

.chat-image-dialog {
  width: min(96vw, 1000px);
}

.chat-model-dialog :deep(.van-dialog__content),
.resolve-dialog :deep(.van-dialog__content),
.image-crop-dialog :deep(.van-dialog__content),
.chat-image-dialog :deep(.van-dialog__content) {
  max-height: 70vh;
  overflow-y: auto;
}

.chat-model-dialog__footer,
.edit-question-dialog__footer,
.active-reply-dialog__footer,
.chat-ban-dialog__footer,
.chat-image-dialog__footer {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  padding: 12px 16px;
}

.edit-question-dialog__body {
  padding: 4px 16px 0;
}

.edit-question-dialog__textarea {
  width: 100%;
  min-height: 120px;
  padding: 10px;
  box-sizing: border-box;
  border: 1px solid var(--line, rgba(0, 0, 0, 0.12));
  border-radius: 8px;
  font: inherit;
  resize: vertical;
}

.resolve-dialog__actions {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
}

.image-crop-dialog__footer {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
}

.recommendation-keyword-field {
  border: 1px solid var(--line, rgba(0, 0, 0, 0.12));
  border-radius: 8px;
  overflow: hidden;
}

/* 弹出菜单动画：裁切遮罩展开——菜单内容完全静止，用 clip-path 遮罩
   从触发钮所在角落向对角逐帧揭开（inset 对角擦除 = 菜单在原地「拓展」）。
   teleport 到 body，用 body > 前缀覆盖 vant 的 van-popover-zoom 过渡类 */
body > .van-popover.van-popover-zoom-enter-active,
body > .van-popover.van-popover-zoom-leave-active {
  transition: clip-path 0.34s cubic-bezier(0.32, 0.94, 0.36, 1);
}

body > .van-popover.van-popover-zoom-leave-active {
  transition-duration: 0.2s;
}

/* 遮罩起点随 placement：触发钮所在角的全遮 inset 形态（top right bottom left） */
body > .van-popover[data-popper-placement="bottom-end"],
body > .van-popover[data-popper-placement="bottom"] { --clip-from: inset(0 100% 100% 0); }

body > .van-popover[data-popper-placement="bottom-start"] { --clip-from: inset(0 0 100% 100%); }

body > .van-popover[data-popper-placement="top-end"],
body > .van-popover[data-popper-placement="top"] { --clip-from: inset(100% 100% 0 0); }

body > .van-popover[data-popper-placement="top-start"] { --clip-from: inset(100% 0 0 100%); }

body > .van-popover[data-popper-placement="left"] { --clip-from: inset(0 100% 0 0); }

body > .van-popover[data-popper-placement="right"] { --clip-from: inset(0 0 0 100%); }

/* 中和 vant 自带 zoom 的 scale/opacity（否则缩放淡入和遮罩展开叠加打架） */
body > .van-popover.van-popover-zoom-enter-from,
body > .van-popover.van-popover-zoom-enter-to,
body > .van-popover.van-popover-zoom-enter-active,
body > .van-popover.van-popover-zoom-leave-active,
body > .van-popover.van-popover-zoom-leave-to {
  transform: none;
  opacity: 1;
}

body > .van-popover.van-popover-zoom-enter-from {
  clip-path: var(--clip-from, inset(0 100% 100% 0));
}

body > .van-popover.van-popover-zoom-enter-to {
  clip-path: inset(0 0 0 0);
}

body > .van-popover.van-popover-zoom-leave-to {
  clip-path: var(--clip-from, inset(0 100% 100% 0));
}
</style>
