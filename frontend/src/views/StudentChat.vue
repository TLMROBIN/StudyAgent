<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import { rememberConversation, recalledConversation } from '../utils/chatSession'

import PhysicsLinks from '../components/PhysicsLinks.vue'
import CampusTrialNotice from '../components/CampusTrialNotice.vue'
import { shouldShowCampusInteropNotice } from '../utils/campusTrialNotice'
import TeachBackPanel, { type TeachBackCarryOverPreview } from '../components/TeachBackPanel.vue'
import { link, contextETag, leaveEntry, initialChat, restorePosition, returnLink } from '../utils/integration'
import { activeHistoryOpenTrace, beginHistoryOpenTrace } from '../utils/historyOpenTrace'
import { observeHints } from '../utils/hintVisibility'
import FormulaEditor from '../components/FormulaEditor.vue'
import GitHubRepoText from '../components/GitHubRepoText.vue'
import { readFormulaSelection, type FormulaSelection } from '../utils/formulaEditor'
import { generation } from '../utils/authSession'
import {
  appendCarryOverToDraft,
  buildStuckCarryOverText,
  buildTeachBackDraftKey,
  buildTeachBackExitKey,
  canStartTeachBackAtMessage,
  clearTeachBackDraft as clearStoredTeachBackDraft,
  clearTeachBackStorageForConversation,
  excerptText,
  groupTeachBackEpisodesForAnchor,
  isExplicitNewTopicIntent,
  isModelAllowedForTeachBack,
  isStaleTeachBackEvent,
  isStandaloneHelpPhrase,
  normalizeTeachBackMode,
  readTeachBackDraft,
  readTeachBackExit,
  readTeachBackPending,
  saveTeachBackExit,
  saveTeachBackPending,
  teachBackTargetLabel,
  teachBackTargetOptionsFor,
  writeTeachBackDraft,
  type TeachBackEpisodeGroup,
  type TeachBackExitPointer,
  type TeachBackRetryCandidate,
} from '../utils/teachBack'

import { useAuthorizedAssets } from '../composables/useAuthorizedAssets'
import { useAuthStore } from '../stores/auth'
import {
  api,
  ChatGenerationInProgressError,
  controlTeachBack,
  fetchEnabledAgentRoles,
  isRoleSnapshotApplied,
  normalizeAgentRoleSnapshot,
  retryCheckChat,
  retryCheckTeachBack,
  StreamResponseError,
  streamTeachBack,
  type AgentRolePublic,
  type ChatModelOption,
  type ChatModelStatus,
  type ChatRetryRoleStatus,
  type ChatSubjectOption,
  type ChatConversationRead,
  type ChatMessageAttachment,
  type ChatMessageRead,
  type TeachBackSummary,
  type TeachBackTarget,
  type TeachBackTurn,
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
  type QuestionInputOrigin,
  type QuestionRecommendation,
} from '../utils/api'
import {
  clearPreferredRoleSubject,
  resolveRoleForExistingConversation,
  resolveRoleForNewSession,
  setPreferredRole,
} from '../utils/preferredRole'
import { isValidQuestionInputOrigin, parsePositiveIntQuery } from '../utils/questionProfile'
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
const STARTER_PROMPTS = [
  '我已经读完题目，但还不知道第一步该做什么。',
  '我试过一种方法，卡在这里了：',
  '请先帮我检查已知条件，不要直接给答案。',
]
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
const latestQuestionImage = computed(() => {
  for (let index = messages.value.length - 1; index >= 0; index--) {
    const message = messages.value[index]
    const attachment = message.attachment
    if (message.role === 'user' && (message.delivery_status || 'completed') === 'completed'
      && attachment?.url && attachment.content_type.startsWith('image/')) {
      return attachment
    }
  }
  return null
})
const material = ref<any>(null)
const pictures = ref<string[]>([])
const contextUnavailable = ref(false)
const showCampusTrialNotice = computed(() =>
  shouldShowCampusInteropNotice({
    returnLink: returnLink.value,
    hasMaterial: Boolean(material.value),
    contextUnavailable: contextUnavailable.value,
  }),
)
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
  const opening = activeHistoryOpenTrace()
  contextUnavailable.value = true
  try {
    const prefix = 'conversations/' + id
    const {data, headers} = await link(prefix + '/context', undefined, undefined, opening)
    if (turn !== reading) return
    const etag = headers.get('ETag')
    if (!etag) return
    contextETag.value = etag
    for (const asset of data.context.images || []) {
      const result = await link(prefix + '/images/' + asset.asset_id, undefined, undefined, opening)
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
  volatileTeachBackExits.clear()
  streamAbortController?.abort()
  activeReplyController?.abort()
  resetTeachBackState({ clearSummary: true })
  volatileTeachBackDrafts.clear()
}

function recheckMaterial() {
  const id = currentConversationId.value
  if (id && teachBackActive.value) void refreshTeachBackSummary(id)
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
const chatBanDialogVisible = ref(false)
const chatBanDialogMessage = ref('')
const router = useRouter()
const route = useRoute()
const profileReturnSubject = ref<string | null>(null)
const locatedMessageId = ref<number | null>(null)
let conversationNavigationTicket = 0
let conversationLoadController: AbortController | null = null
let locatingFromProfile = false

function invalidateConversationNavigation() {
  conversationNavigationTicket += 1
  locatingFromProfile = false
  conversationLoadController?.abort()
  conversationLoadController = null
}
defineExpose({
  openHistory: () => { historyOpen.value = true },
  newQuestion: () => { if (!sending.value && !resolveSubmitting.value) startNewConversation() },
  openNotices: () => { noticesOpen.value = true },
})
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
const messageInputRef = ref<{ $el?: HTMLElement } | null>(null)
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
const modelPickerTrigger = ref<HTMLButtonElement | null>(null)
const rolePickerOpen = ref(false)
const rolePickerTrigger = ref<HTMLButtonElement | null>(null)
const chosenModel = shallowRef<ChatModelOption | null>(null)
const modelCatalogLoaded = ref(false)
let modelCatalogRequest = 0
const agentRoles = ref<AgentRolePublic[]>([])
let agentRolesRequestSeq = 0
const selectedAgentRole = computed(() => (
  form.roleId === null ? null : (agentRoles.value.find((item) => item.id === form.roleId) ?? null)
))
const showRoleTrigger = computed(() => (
  agentRoles.value.length > 0
  && !teachBackActive.value
  && !teachBackPickerOpen.value
  && !teachBackExitBlocksSend.value
))
const showEmptyRoleQuickbar = computed(() => (
  !messages.value.length
  && !material.value
  && !contextUnavailable.value
  && showRoleTrigger.value
))
const conversationUsedPartner = computed(() => (
  messages.value.some((item) => item.role === 'assistant' && isRoleSnapshotApplied(item.agent_role_snapshot))
))
const showRoleTeachBackHint = computed(() => Boolean(
  !teachBackActive.value
  && !teachBackPickerOpen.value
  && !teachBackExitBlocksSend.value
  && !sending.value
  && form.subject === '物理'
  && currentConversationId.value
  && form.roleId === null
  && conversationUsedPartner.value
  && !teachBack.value?.available,
))
const roleTriggerAriaLabel = computed(() => (
  selectedAgentRole.value
    ? `选择答疑搭档，当前：${selectedAgentRole.value.display_name}`
    : '选择答疑搭档，当前：标准导师'
))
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
const composerEditingLocked = computed(() => (
  !selectedSubject.value
  || contextUnavailable.value
  || currentConversationArchived.value
  || currentConversationResolved.value
  || (!currentConversationId.value && activeConversationLimitReached.value)
))
const composerLocked = computed(() => composerEditingLocked.value || teachBackExitBlocksSend.value)
const composerLockMessage = computed(() => {
  if (subjectUnavailableMessage.value) return subjectUnavailableMessage.value
  if (currentConversationArchived.value) return '归档对话仅可查看，请先恢复为未归档对话。'
  if (currentConversationResolved.value) return '已解决对话仅可查看，请先从“更多”中恢复为继续思考。'
  if (!currentConversationId.value && activeConversationLimitReached.value) return `${CONVERSATION_LIMIT_MESSAGE}，再新建。`
  return ''
})

// ---- Teach-back ("换我来讲") state & helpers ----
const teachBack = ref<TeachBackSummary | null>(null)
const teachBackUnsupported = ref(false)
const teachBackPickerOpen = ref(false)
const teachBackTriggerRef = ref<HTMLButtonElement | null>(null)
const teachBackInputRef = ref<{ $el?: HTMLElement } | null>(null)
const teachBackInput = ref('')
const teachBackComposerComposing = ref(false)
const teachBackStorageRestricted = ref(false)
const teachBackStarting = ref(false)
const teachBackSending = ref(false)
const teachBackStopping = ref(false)
const teachBackSubmittedLock = ref(false)
const teachBackExit = shallowRef<TeachBackExitPointer | null>(null)
const teachBackExitBusy = ref<'stopping' | 'checking' | null>(null)
const teachBackStoppingExitState = computed(() => (
  teachBackExit.value ? (teachBackExitBusy.value ?? 'unconfirmed') : 'idle'
))
const teachBackExitStorageRestricted = ref(false)
const teachBackExitSettling = ref(false)
const teachBackExitCanSendOrdinary = ref(false)
const teachBackExitBlocksSend = computed(() => Boolean(teachBackExit.value) && !teachBackExitCanSendOrdinary.value)
const canControlTeachBackExit = computed(() => !currentConversationArchived.value && !currentConversationResolved.value
  && !authStore.user?.chat_banned && !authStore.user?.must_change_password)
const volatileTeachBackExits = new Map<string, TeachBackExitPointer>()
let teachBackExitController: AbortController | null = null
const teachBackActiveRequest = ref<{
  requestId: string
  conversationId: number
  episodeId: string
  anchorMessageId: number
  target: TeachBackTarget
  message: string
} | null>(null)
const teachBackRetryCandidate = shallowRef<TeachBackRetryCandidate | null>(null)
const teachBackRetryChecking = ref(false)
const teachBackErrorNotice = ref('')
const teachBackLocalPrompt = ref<'help' | 'new_topic' | null>(null)
const teachBackDefaultModelSnapshot = ref<string | null>(null)
const teachBackExpandedEpisodes = ref<Set<string>>(new Set())
const teachBackCarryOver = ref<TeachBackCarryOverPreview | null>(null)
const teachBackCarryOverUndoDraft = ref<string | null>(null)
const teachBackCompletedBanner = ref<{ episodeId: string; text: string } | null>(null)
let teachBackPendingTargetChangeDraft = ''
let teachBackAbortController: AbortController | null = null
let teachBackRunSeq = 0
let openConversationSeq = 0
let hydratingTeachBackDraft = false
const announcedTeachBackRequests = new Set<string>()
const volatileTeachBackDrafts = new Map<string, string>()

const teachBackActive = computed(() => Boolean(!teachBackExit.value && teachBack.value?.available && teachBack.value.mode !== 'ordinary'))
const teachBackMode = computed(() => teachBack.value?.mode ?? 'ordinary')
const teachBackTargetOptions = computed(() => teachBackTargetOptionsFor(teachBack.value?.allowed_targets))
const teachBackAnchorMessage = computed(() => {
  const anchorId = teachBack.value?.anchor_message_id ?? teachBack.value?.latest_anchor_message_id
  if (!anchorId) return null
  return messages.value.find((item) => item.role === 'assistant' && item.id === anchorId) || null
})
const teachBackTaskStartMessage = computed(() => {
  const startId = teachBack.value?.task_start_message_id
  if (startId) {
    const matched = messages.value.find((item) => item.id === startId)
    if (matched) return matched
  }
  return messages.value.find((item) => item.role === 'user' && (item.delivery_status || 'completed') === 'completed') || null
})
const teachBackTaskImageAttachment = computed<ChatMessageAttachment | null>(() => {
  const imageMessageId = teachBack.value?.task_image_message_id
  if (imageMessageId !== undefined) {
    const attachment = messages.value.find(item => item.id === imageMessageId)?.attachment
    return attachment?.content_type.startsWith('image/') ? attachment : null
  }
  const startMsg = teachBackTaskStartMessage.value
  if (startMsg?.attachment?.content_type.startsWith('image/')) return startMsg.attachment
  const startIdx = startMsg ? messages.value.indexOf(startMsg) : 0
  const slice = startIdx >= 0 ? messages.value.slice(startIdx) : messages.value
  for (const item of slice) {
    if (item.role === 'user' && item.attachment?.content_type.startsWith('image/')) {
      return item.attachment
    }
  }
  return null
})
const teachBackQuestionExcerpt = computed(() => {
  const raw = teachBackTaskStartMessage.value?.content
  if (!raw || raw === IMAGE_ONLY_PLACEHOLDER) return teachBackTaskImageAttachment.value ? '[题图问题]' : ''
  return excerptText(raw, 72)
})
const teachBackAnchorExcerpt = computed(() => excerptText(teachBackAnchorMessage.value?.content, 80))
const teachBackActiveEpisodeTurnCount = computed(() => {
  const ep = teachBack.value?.episode_id
  if (!ep || !teachBack.value) return 0
  return teachBack.value.turns.filter((turn) => turn.episode_id === ep).length
})
const teachBackDraftKey = computed(() => buildTeachBackDraftKey(
  authStore.user?.id,
  form.subject,
  currentConversationId.value,
  teachBack.value?.episode_id ?? null,
))
const teachBackModelCheck = computed(() => {
  if (!selectedModel.value) return { allowed: false, reason: '当前模型暂不可用，讲解稿已保留。' }
  if (selectedModelProblem.value) {
    return { allowed: false, reason: `当前模型不可用（${selectedModelProblem.value}），讲解稿已保留。` }
  }
  return isModelAllowedForTeachBack(teachBack.value, selectedModel.value)
})
const teachBackDefaultModelChanged = computed(() => Boolean(
  teachBackActive.value
  && !chosenModel.value
  && teachBackDefaultModelSnapshot.value
  && defaultModel.value?.key
  && teachBackDefaultModelSnapshot.value !== defaultModel.value.key,
))
const canRetryTeachBack = computed(() => {
  const candidate = teachBackRetryCandidate.value
  const tb = teachBack.value
  if (!candidate || !tb || !teachBackActive.value || !tb.available) return false
  if (teachBackSending.value || teachBackStopping.value || teachBackSubmittedLock.value) return false
  if (!teachBackModelCheck.value.allowed || teachBackDefaultModelChanged.value) return false
  return candidate.conversationId === currentConversationId.value
    && candidate.episodeId === tb.episode_id
    && candidate.message === teachBackInput.value.trim()
    && candidate.llmModel === (selectedModel.value?.key ?? '')
    && candidate.explicitModel === Boolean(chosenModel.value)
    && candidate.deepReasoning === (form.deepReasoning && canUseDeepReasoning.value)
})
const canSendTeachBack = computed(() => Boolean(
  teachBackActive.value
  && teachBack.value?.available
  && !teachBack.value?.pending
  && teachBackInput.value.trim()
  && !teachBackSending.value
  && !teachBackStopping.value
  && !teachBackSubmittedLock.value
  && teachBackModelCheck.value.allowed
  && !teachBackDefaultModelChanged.value,
))

function setTeachBackTriggerRef(el: unknown) {
  teachBackTriggerRef.value = el instanceof HTMLButtonElement ? el : null
}

function canShowTeachBackTrigger(index: number): boolean {
  return canStartTeachBackAtMessage({
    role: authStore.user?.role,
    subject: form.subject,
    conversationId: currentConversationId.value,
    archived: currentConversationArchived.value,
    resolved: currentConversationResolved.value,
    hasIntegrationContext: Boolean(material.value || contextUnavailable.value),
    teachBack: teachBack.value,
    teachBackUnsupported: teachBackUnsupported.value,
    sending: sending.value,
    teachBackSending: teachBackSending.value,
    hasStoppedQuestion: Boolean(stoppedQuestion.value),
    messages: messages.value,
    messageIndex: index,
  }) && !teachBackPickerOpen.value && teachBackStoppingExitState.value === 'idle'
}

function episodesForAnchor(anchorId?: number): TeachBackEpisodeGroup[] {
  return groupTeachBackEpisodesForAnchor(teachBack.value, anchorId)
}

function isEpisodeExpanded(group: TeachBackEpisodeGroup): boolean {
  return group.isActive || teachBackExpandedEpisodes.value.has(group.episodeId)
}

function toggleEpisodeExpanded(episodeId: string) {
  const next = new Set(teachBackExpandedEpisodes.value)
  if (next.has(episodeId)) next.delete(episodeId)
  else next.add(episodeId)
  teachBackExpandedEpisodes.value = next
}

function resetTeachBackState(options: { clearSummary?: boolean; keepCarryOver?: boolean } = {}) {
  teachBackRunSeq += 1
  teachBackAbortController?.abort()
  teachBackAbortController = null
  teachBackPickerOpen.value = false
  teachBackStarting.value = false
  teachBackSending.value = false
  teachBackStopping.value = false
  teachBackSubmittedLock.value = false
  teachBackActiveRequest.value = null
  teachBackRetryCandidate.value = null
  teachBackRetryChecking.value = false
  teachBackErrorNotice.value = ''
  teachBackLocalPrompt.value = null
  teachBackDefaultModelSnapshot.value = null
  teachBackCompletedBanner.value = null
  teachBackPendingTargetChangeDraft = ''
  hydratingTeachBackDraft = true
  teachBackInput.value = ''
  hydratingTeachBackDraft = false
  if (!options.keepCarryOver) {
    teachBackCarryOver.value = null
    teachBackCarryOverUndoDraft.value = null
  }
  if (options.clearSummary) {
    teachBackExitController?.abort()
    teachBackExitController = null
    teachBackExit.value = null
    teachBackExitBusy.value = null
    teachBackExitStorageRestricted.value = false
    teachBackExitSettling.value = false
    teachBackExitCanSendOrdinary.value = false
    teachBack.value = null
    teachBackExpandedEpisodes.value = new Set()
  }
}

watch(teachBackInput, (value) => {
  if (hydratingTeachBackDraft) return
  teachBackLocalPrompt.value = null
  if (teachBackRetryCandidate.value && value.trim() !== teachBackRetryCandidate.value.message) {
    teachBackRetryCandidate.value = null
  }
  const key = teachBackDraftKey.value
  if (key) {
    const ok = saveTeachBackDraftInPage(key, value)
    teachBackStorageRestricted.value = !ok && Boolean(value.trim())
  }
}, { flush: 'sync' })

watch([chosenModel, () => form.deepReasoning], () => {
  if (teachBackRetryCandidate.value) {
    const c = teachBackRetryCandidate.value
    if (
      c.llmModel !== (selectedModel.value?.key ?? '')
      || c.explicitModel !== Boolean(chosenModel.value)
      || c.deepReasoning !== (form.deepReasoning && canUseDeepReasoning.value)
    ) {
      teachBackRetryCandidate.value = null
    }
  }
})

watch(() => authStore.user?.id, (nextId, prevId) => {
  if (prevId !== undefined && nextId !== prevId) {
    freezeChat()
    resetPendingImage()
    clearLocalAttachmentUrls()
  }
})

function confirmTeachBackDefaultModelChange() {
  teachBackDefaultModelSnapshot.value = defaultModel.value?.key ?? null
}

function focusTeachBackTextarea() {
  void nextTick(() => {
    const textarea = teachBackInputRef.value?.$el?.querySelector<HTMLTextAreaElement>('textarea')
    textarea?.focus()
  })
}

function focusOrdinaryTextarea() {
  void nextTick(() => {
    const textarea = messageInputRef.value?.$el?.querySelector<HTMLTextAreaElement>('textarea')
    textarea?.focus()
  })
}

function getTeachBackComposerSelection() {
  const input = teachBackInputRef.value?.$el?.querySelector('textarea')
  if (input?.value === teachBackInput.value) return readFormulaSelection(input)
}

async function restoreTeachBackComposerSelection(selection: FormulaSelection) {
  const expectedKey = teachBackDraftKey.value
  await nextTick()
  const input = teachBackInputRef.value?.$el?.querySelector('textarea')
  if (!input || input.disabled || input.value !== teachBackInput.value || expectedKey !== teachBackDraftKey.value) return
  input.setSelectionRange(selection.selectionStart, selection.selectionEnd, selection.selectionDirection)
  input.focus({ preventScroll: true })
}

function loadTeachBackDraftForCurrentEpisode() {
  const key = teachBackDraftKey.value
  const { value, storageAvailable } = readTeachBackDraft(key)
  teachBackStorageRestricted.value = !storageAvailable
  hydratingTeachBackDraft = true
  teachBackInput.value = volatileTeachBackDrafts.get(key) ?? value
  hydratingTeachBackDraft = false
}

function saveTeachBackDraftInPage(key: string, value: string): boolean {
  if (!key) return false
  const saved = writeTeachBackDraft(key, value)
  if (saved || !value.trim()) volatileTeachBackDrafts.delete(key)
  else volatileTeachBackDrafts.set(key, value)
  return saved
}

function clearTeachBackDraft(key: string) {
  volatileTeachBackDrafts.delete(key)
  clearStoredTeachBackDraft(key)
}

function parkedTeachBackDraftKey(summary: TeachBackSummary): string {
  const anchor = summary.anchor_message_id
  return anchor && summary.target
    ? buildTeachBackDraftKey(authStore.user?.id, form.subject, currentConversationId.value, `draft-${anchor}-${summary.target}`)
    : ''
}

function openTeachBackPicker() {
  if (teachBackExit.value || !teachBack.value?.available || teachBack.value.mode !== 'ordinary' || teachBackUnsupported.value) return
  teachBackCarryOver.value = null
  teachBackErrorNotice.value = ''
  teachBackPickerOpen.value = true
}

function cancelTeachBackPicker() {
  teachBackPickerOpen.value = false
  teachBackPendingTargetChangeDraft = ''
  void nextTick(() => {
    teachBackTriggerRef.value?.focus()
  })
}

function extractTeachBackApiError(error: unknown): { status: number | null; code?: string; message: string; currentVersion?: number } {
  if (error instanceof StreamResponseError) {
    return {
      status: error.status,
      code: error.code,
      message: error.message,
      currentVersion: error.currentVersion,
    }
  }
  const status = requestStatus(error)
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const obj = detail as Record<string, unknown>
    return {
      status,
      code: typeof obj.code === 'string' ? obj.code : undefined,
      message: typeof obj.message === 'string' ? obj.message : '',
      currentVersion: typeof obj.current_version === 'number' ? obj.current_version : undefined,
    }
  }
  return {
    status,
    message: typeof detail === 'string' ? detail : requestErrorMessage(error),
  }
}

async function refreshTeachBackSummary(conversationId: number): Promise<TeachBackSummary | null> {
  if (teachBackExit.value) return null
  const run = teachBackRunSeq
  const gen = generation()
  const expectedUserId = authStore.user?.id
  try {
    const { data } = await api.get<ChatConversationRead>(`/chat/history/${conversationId}`)
    if (run !== teachBackRunSeq || teachBackExit.value || generation() !== gen
      || authStore.user?.id !== expectedUserId || currentConversationId.value !== conversationId) {
      return null
    }
    if (data.teach_back && teachBack.value?.conversation_id === conversationId
      && data.teach_back.version < teachBack.value.version) return teachBack.value
    showTeachBackSummary(conversationId, data.teach_back ?? null)
    return teachBackExit.value ? null : teachBack.value
  } catch {
    return null
  }
}

async function startTeachBackWithTarget(target: TeachBackTarget) {
  const cid = currentConversationId.value
  const tb = teachBack.value
  if (!cid || !tb || teachBackExit.value || !tb.available || tb.mode !== 'ordinary' || teachBackStarting.value) return
  const anchorId = tb.latest_anchor_message_id ?? teachBackAnchorMessage.value?.id
  if (!anchorId) return

  const gen = generation()
  const userId = authStore.user?.id
  teachBackStarting.value = true
  teachBackErrorNotice.value = ''
  try {
    const summary = await controlTeachBack(cid, {
      action: 'start',
      expected_version: tb.version,
      anchor_message_id: anchorId,
      target,
    })
    if (generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== cid) return
    showTeachBackSummary(cid, summary)
    if (!teachBackActive.value) return
    teachBackPickerOpen.value = false
    teachBackCompletedBanner.value = null
    teachBackDefaultModelSnapshot.value = defaultModel.value?.key ?? null
    loadTeachBackDraftForCurrentEpisode()
    const parkedKey = parkedTeachBackDraftKey(summary)
    const restored = teachBackPendingTargetChangeDraft
      || (volatileTeachBackDrafts.get(parkedKey) ?? readTeachBackDraft(parkedKey).value)
    teachBackPendingTargetChangeDraft = ''
    if (!teachBackInput.value && restored.trim()) {
      teachBackInput.value = restored
      clearTeachBackDraft(parkedKey)
      ElMessage.info('已保留刚才写下的讲解草稿。')
    }
    screenReaderAnnouncement.value = `已进入换我来讲：${teachBackTargetLabel(summary.target)}。我来听，你先讲。`
    followLatest.value = true
    queueScrollToBottom()
    focusTeachBackTextarea()
  } catch (error) {
    if (generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== cid) return
    const parsed = extractTeachBackApiError(error)
    if (parsed.status === 404 || parsed.status === 405) {
      teachBackUnsupported.value = true
      teachBackPickerOpen.value = false
      ElMessage.info('当前服务暂未开放反向讲解，你的普通草稿仍在。')
      return
    }
    if (parsed.status === 403 && parsed.code === 'teach_back_disabled') {
      teachBackPickerOpen.value = false
      await refreshTeachBackSummary(cid)
      ElMessage.info('反向讲解暂未开放，你的普通草稿仍在。')
      return
    }
    if (parsed.status === 409 && parsed.code === 'teach_back_stale') {
      await refreshTeachBackSummary(cid)
      ElMessage.warning(parsed.message || '这段对话已更新，请确认后再试。')
      return
    }
    if (parsed.code === 'teach_back_invalid_target') {
      await refreshTeachBackSummary(cid)
      ElMessage.info('这一步缺少可读的原题图。可以选择文字目标，或回普通答疑补图。')
      return
    }
    ElMessage.error(parsed.message || '暂时无法开启换我来讲，普通草稿已保留。')
  } finally {
    teachBackStarting.value = false
  }
}

async function changeTeachBackTarget() {
  const cid = currentConversationId.value
  const tb = teachBack.value
  if (!cid || !tb || !tb.episode_id || tb.mode !== 'listening' || teachBackSending.value) return
  await exitTeachBack('manual', { openPickerAfter: true })
}

function getLastStudentTeachBackUtterance(episodeId: string | null): string {
  const currentDraft = teachBackInput.value.trim()
  if (currentDraft) return currentDraft
  if (!episodeId || !teachBack.value) return ''
  const turns = teachBack.value.turns.filter((turn) => turn.episode_id === episodeId)
  return turns[turns.length - 1]?.message?.trim() || ''
}

function currentTeachBackExit(key: string): TeachBackExitPointer | null {
  const pointer = volatileTeachBackExits.get(key) ?? readTeachBackExit(key)
  return pointer?.generation === generation() ? pointer : null
}

function showOrdinaryDuringExit(summary: TeachBackSummary): TeachBackSummary {
  return {
    ...summary,
    mode: 'ordinary',
    episode_id: null,
    target: null,
    anchor_message_id: null,
  }
}

function rememberTeachBackExit(key: string, pointer: TeachBackExitPointer, cid: number) {
  volatileTeachBackExits.set(key, pointer)
  teachBackExitStorageRestricted.value = !saveTeachBackExit(key, pointer)
  // Revoke the lecture viewer before issuing either network request.
  resetTeachBackState({ keepCarryOver: true })
  teachBackExit.value = pointer
  teachBackExitSettling.value = false
  teachBackExitCanSendOrdinary.value = false
  const userId = authStore.user?.id
  const saved = readTeachBackPending(userId)
  if (saved?.conversationId === cid && saved.episodeId === pointer.episodeId) saveTeachBackPending(userId, null)
}

function activeRequestForTeachBackEpisode(cid: number, episodeId: string) {
  const request = teachBackActiveRequest.value
  return request?.conversationId === cid && request.episodeId === episodeId ? request : null
}

function showTeachBackSummary(cid: number, summary: TeachBackSummary | null) {
  const key = buildTeachBackExitKey(authStore.user?.id, cid)
  let pointer = currentTeachBackExit(key)
  if (summary?.conversation_id !== cid) summary = null
  if (!pointer && key && summary && !summary.available && summary.mode !== 'ordinary' && summary.episode_id) {
    pointer = {
      generation: generation(),
      version: summary.version,
      episodeId: summary.episode_id,
      requestId: summary.pending_request_id ?? activeRequestForTeachBackEpisode(cid, summary.episode_id)?.requestId ?? null,
      reason: 'disabled',
    }
    rememberTeachBackExit(key, pointer, cid)
  }
  if (pointer) {
    if (summary && teachBackExitConfirmed(summary, cid, pointer)) {
      confirmTeachBackExit(key, summary)
    } else {
      teachBackExit.value = pointer
      teachBackExitStorageRestricted.value = !readTeachBackExit(key)
      teachBackExitSettling.value = isOriginalTeachBackSettlement(summary, pointer)
      updateTeachBackExitSendPermission(summary, pointer)
      teachBack.value = summary && showOrdinaryDuringExit(summary)
    }
  } else {
    teachBack.value = summary
  }
}

function isOriginalTeachBackSettlement(summary: TeachBackSummary | null, pointer: TeachBackExitPointer): boolean {
  return summary?.pending_status === 'unsettled' && Boolean(pointer.requestId)
    && summary.pending_request_id === pointer.requestId
}

function updateTeachBackExitSendPermission(summary: TeachBackSummary | null, pointer: TeachBackExitPointer) {
  teachBackExitCanSendOrdinary.value = Boolean(summary && summary.version >= pointer.version
    && summary.mode === 'ordinary' && !summary.episode_id && isOriginalTeachBackSettlement(summary, pointer))
}

function teachBackExitConfirmed(summary: TeachBackSummary | null, cid: number, pointer: TeachBackExitPointer): boolean {
  return Boolean(summary && summary.conversation_id === cid && summary.version >= pointer.version
    && summary.mode === 'ordinary' && !summary.episode_id && !summary.pending && !summary.pending_request_id)
}

function confirmTeachBackExit(key: string, summary: TeachBackSummary) {
  saveTeachBackExit(key, null)
  volatileTeachBackExits.delete(key)
  teachBack.value = summary
  teachBackExit.value = null
  teachBackExitStorageRestricted.value = false
  teachBackExitSettling.value = false
  teachBackExitCanSendOrdinary.value = false
  screenReaderAnnouncement.value = '已确认退出讲解。'
}

async function exitTeachBack(
  reason: 'manual' | 'stuck',
  options: { openPickerAfter?: boolean; preserveDraftToOrdinary?: boolean } = {},
): Promise<boolean> {
  const cid = currentConversationId.value
  const userId = authStore.user?.id
  const tb = teachBack.value
  if (!cid || !tb?.episode_id || !teachBackActive.value || teachBackExit.value) return false
  const key = buildTeachBackExitKey(userId, cid)
  if (!key) return false

  const active = activeRequestForTeachBackEpisode(cid, tb.episode_id)
  const saved = readTeachBackPending(userId)
  const pointer: TeachBackExitPointer = {
    generation: generation(),
    version: tb.version,
    episodeId: tb.episode_id,
    reason,
    requestId: active?.requestId ?? tb.pending_request_id
      ?? (saved?.conversationId === cid && saved.episodeId === tb.episode_id ? saved.requestId : null),
  }
  const lastUtterance = getLastStudentTeachBackUtterance(tb.episode_id) || active?.message || ''
  const draftKey = teachBackDraftKey.value
  const draft = teachBackInput.value || (volatileTeachBackDrafts.get(draftKey) ?? readTeachBackDraft(draftKey).value)
  if (options.preserveDraftToOrdinary && draft.trim()) {
    teachBackCarryOverUndoDraft.value = form.message
    form.message = appendCarryOverToDraft(form.message, draft)
  } else {
    if (draft.trim()) saveTeachBackDraftInPage(parkedTeachBackDraftKey(tb), draft)
    if (reason === 'stuck') {
      teachBackCarryOver.value = { target: tb.target, lastUtterance: excerptText(lastUtterance, 120) }
    }
  }
  clearTeachBackDraft(draftKey)
  rememberTeachBackExit(key, pointer, cid)
  teachBack.value = showOrdinaryDuringExit(tb)
  focusOrdinaryTextarea()

  const confirmed = await settleTeachBackExit('initial')
  if (confirmed && options.openPickerAfter && generation() === pointer.generation
    && currentConversationId.value === cid && authStore.user?.id === userId && !teachBackExit.value) {
    teachBackPendingTargetChangeDraft = draft
    teachBackPickerOpen.value = true
  }
  return confirmed
}

async function settleTeachBackExit(action: 'initial' | 'check' | 'retry'): Promise<boolean> {
  const pointer = teachBackExit.value
  const cid = currentConversationId.value
  const userId = authStore.user?.id
  if (!pointer || !cid || teachBackExitBusy.value || generation() !== pointer.generation) return false
  const key = buildTeachBackExitKey(userId, cid)
  if (!key) return false

  const controller = new AbortController()
  teachBackExitController = controller
  teachBackExitBusy.value = action === 'check' ? 'checking' : 'stopping'
  const config = { signal: controller.signal, timeout: 10000 }
  const isCurrent = () => teachBackExitController === controller && teachBackExit.value === pointer
    && currentConversationId.value === cid && authStore.user?.id === userId && generation() === pointer.generation
  let archived = currentConversationArchived.value
  const readStatus = async () => {
    const { data } = await api.get<ChatConversationRead>(`/chat/history/${cid}`, config)
    if (!isCurrent() || data.id !== cid) return null
    archived = data.is_archived
    currentConversationResolved.value = data.resolved
    const conversation = currentConversation.value
    if (conversation) conversation.is_archived = data.is_archived
    const summary = data.teach_back
    if (!summary || summary.conversation_id !== cid || summary.version < pointer.version) return null
    updateTeachBackExitSendPermission(summary, pointer)
    if (isOriginalTeachBackSettlement(summary, pointer)) teachBackExitSettling.value = true
    return summary
  }
  const stop = async (requestId: string) => {
    const { data } = await api.delete<{ stopped: boolean; pending?: boolean; conversation_id: number | null }>(
      `/chat/requests/${encodeURIComponent(requestId)}`, config,
    )
    if (isCurrent() && data.conversation_id === cid && data.stopped && data.pending) {
      teachBackExitSettling.value = true
    }
  }
  const sameEpisode = (summary: TeachBackSummary) => summary.episode_id === pointer.episodeId
    && (!summary.pending_request_id || summary.pending_request_id === pointer.requestId)
  const canRetry = () => !archived && canControlTeachBackExit.value

  try {
    if (action === 'initial' && canRetry() && pointer.requestId) {
      // A stop error is ambiguous. A later explicit status check can confirm the result.
      await stop(pointer.requestId)
      if (!isCurrent()) return false
    }
    let summary = await readStatus()
    if (!summary || !isCurrent()) return false
    if (action === 'retry' && canRetry() && !teachBackExitSettling.value && pointer.requestId
      && summary.pending_request_id === pointer.requestId
      && (sameEpisode(summary) || (summary.mode === 'ordinary' && !summary.episode_id))) {
      await stop(pointer.requestId)
      if (!isCurrent()) return false
      summary = await readStatus()
      if (!summary || !isCurrent()) return false
    }
    if (action !== 'check' && canRetry() && summary.mode !== 'ordinary' && sameEpisode(summary)) {
      summary = await controlTeachBack(cid, {
        action: 'exit',
        expected_version: summary.version,
        episode_id: pointer.episodeId,
        reason: pointer.reason === 'disabled' ? 'manual' : pointer.reason,
      }, config)
    }
    if (!isCurrent() || summary.conversation_id !== cid || summary.version < pointer.version) return false
    updateTeachBackExitSendPermission(summary, pointer)
    if (isOriginalTeachBackSettlement(summary, pointer)) teachBackExitSettling.value = true
    if (!teachBackExitConfirmed(summary, cid, pointer)) return false
    confirmTeachBackExit(key, summary)
    void loadChatModels().catch(console.error)
    return true
  } catch {
    return false
  } finally {
    if (teachBackExitController === controller) {
      teachBackExitController = null
      teachBackExitBusy.value = null
    }
  }
}

function refreshUnconfirmedTeachBackStop() {
  void settleTeachBackExit('check')
}

function applyTeachBackCarryOver() {
  const preview = teachBackCarryOver.value
  if (!preview) return
  const text = buildStuckCarryOverText(preview.target, preview.lastUtterance)
  teachBackCarryOverUndoDraft.value = form.message
  form.message = appendCarryOverToDraft(form.message, text)
  teachBackCarryOver.value = null
  screenReaderAnnouncement.value = '已把刚才的卡点追加到普通输入框，请确认后再发送。'
  focusOrdinaryTextarea()
}

function dismissTeachBackCarryOver() {
  teachBackCarryOver.value = null
  focusOrdinaryTextarea()
}

function undoTeachBackCarryOver() {
  if (teachBackCarryOverUndoDraft.value === null) return
  form.message = teachBackCarryOverUndoDraft.value
  teachBackCarryOverUndoDraft.value = null
  screenReaderAnnouncement.value = '已撤回刚才带入的卡点，原普通草稿已恢复。'
  focusOrdinaryTextarea()
}

function teachBackFailureMessage(error: unknown): string {
  const parsed = extractTeachBackApiError(error)
  if (parsed.code === 'topic_classifier_unavailable') {
    return parsed.message || '学科识别暂时繁忙，内容已保留，本次不扣答疑次数。'
  }
  if (parsed.code === 'teach_back_unverified') {
    return parsed.message || '这次没能核对，草稿已保留。'
  }
  if (parsed.code === 'quota_settlement_unconfirmed') {
    return parsed.message || '回复已保存，额度结算未确认。请查看记录，暂勿重复提交。'
  }
  if (parsed.code === 'teach_back_stale') {
    return parsed.message || '这段对话已更新，请确认后再发。'
  }
  if (parsed.code === 'request_conflict') {
    return parsed.message || '这条请求状态已变化，请先确认最新记录。'
  }
  if (parsed.code === 'chat_replay_unavailable' || parsed.code === 'chat_resume_not_found') {
    return parsed.message || '原请求已无法续接，请先查看学习记录。'
  }
  if (parsed.code === 'teach_back_disabled') {
    return parsed.message || '反向讲解暂未开放，普通草稿仍在。'
  }
  if (parsed.code === 'llm_quota_exhausted') {
    return parsed.message ? `${parsed.message} 讲解稿已保留，可切换模型。` : '当前模型今日额度已用完，讲解稿已保留，可切换模型。'
  }
  if (parsed.code === 'llm_quota_unavailable') {
    return '暂时无法检查本站额度，讲解稿已保留，请稍后再试。'
  }
  if (parsed.status === 422) {
    return parsed.message || '请检查输入内容或所选模型后重试，讲解稿已保留。'
  }
  if (parsed.status === 404) {
    return '当前记录不可见或已更新，请刷新学习记录。'
  }
  if (isOffline()) {
    return '网络连接已断开，恢复网络后请先查看记录。讲解稿已保留。'
  }
  return parsed.message || '这次没能完成核对，讲解稿已保留。'
}

function sendTeachBackMessage() {
  if (!canSendTeachBack.value) return
  const text = teachBackInput.value.trim()
  if (!text) return
  if (isStandaloneHelpPhrase(text)) {
    teachBackLocalPrompt.value = 'help'
    screenReaderAnnouncement.value = '如果你卡住了，可以直接点返回普通答疑，不会扣次数。'
    return
  }
  if (isExplicitNewTopicIntent(text)) {
    teachBackLocalPrompt.value = 'new_topic'
    screenReaderAnnouncement.value = '这段还在讲原来的题。要换题或发新图，请回普通答疑。'
    return
  }
  void runTeachBackTurn()
}

async function retryTeachBackTurn() {
  const candidate = teachBackRetryCandidate.value
  const tb = teachBack.value
  if (!candidate || !tb || !canRetryTeachBack.value || teachBackRetryChecking.value) return

  const gen = generation()
  const userId = authStore.user?.id
  teachBackRetryChecking.value = true
  teachBackErrorNotice.value = ''
  try {
    const check = await retryCheckTeachBack(candidate.failedRequestId, {
      kind: 'teach_back',
      conversation_id: candidate.conversationId,
      episode_id: candidate.episodeId,
      expected_version: tb.version,
      message: candidate.message,
      llm_model: candidate.llmModel,
      explicit_model: candidate.explicitModel,
      deep_reasoning: candidate.deepReasoning,
    })
    if (generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== candidate.conversationId) return
    if (check.retry_allowed === false || check.can_retry === false) {
      teachBackRetryCandidate.value = null
      teachBackErrorNotice.value = check.reason || '上次请求已不可直接重试，请查看记录或修改后再发。'
      await refreshTeachBackSummary(candidate.conversationId)
      return
    }
    const nextVersion = typeof check.current_version === 'number'
      ? check.current_version
      : (typeof check.version === 'number' ? check.version : tb.version)
    if (teachBack.value) {
      teachBack.value = { ...teachBack.value, version: nextVersion }
    }
    await runTeachBackTurn({ retryOf: candidate.failedRequestId, frozenCandidate: candidate })
  } catch (error) {
    if (generation() !== gen || authStore.user?.id !== userId) return
    teachBackRetryCandidate.value = null
    const msg = teachBackFailureMessage(error)
    teachBackErrorNotice.value = msg
    ElMessage.error(msg)
    if (currentConversationId.value) void refreshTeachBackSummary(currentConversationId.value)
  } finally {
    teachBackRetryChecking.value = false
  }
}

async function resumeTeachBackTurn(requestId: string) {
  const cid = currentConversationId.value
  const tb = teachBack.value
  if (!cid || !tb || !tb.episode_id || teachBackSending.value) return
  await runTeachBackTurn({ resumeRequestId: requestId })
}

async function stopTeachBackTurn() {
  const activeReq = teachBackActiveRequest.value
  const requestId = activeReq?.requestId || teachBack.value?.pending_request_id
  const cid = currentConversationId.value
  if (!requestId || !cid || teachBackStopping.value) return

  const gen = generation()
  const userId = authStore.user?.id
  teachBackStopping.value = true
  const run = ++teachBackRunSeq
  teachBackAbortController?.abort()
  teachBackAbortController = null
  teachBackSending.value = false
  teachBackSubmittedLock.value = false
  teachBackActiveRequest.value = null

  try {
    const { data: stopped } = await api.delete<{ stopped: boolean; pending?: boolean }>(
      `/chat/requests/${encodeURIComponent(requestId)}`,
    )
    if (run !== teachBackRunSeq || generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== cid) return
    const summary = await refreshTeachBackSummary(cid)
    if (run !== teachBackRunSeq || generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== cid) return
    if (activeReq?.message && !teachBackInput.value.trim()) {
      teachBackInput.value = activeReq.message
    }
    if (!stopped.stopped || stopped.pending || !summary || summary.pending) {
      teachBackErrorNotice.value = '停止状态暂未确认，请先查看最新记录。'
      return
    }
    saveTeachBackPending(userId, null)
    if (summary.mode === 'ordinary') {
      ElMessage.info('已更新讲解记录，当前为普通答疑。')
      return
    }
    screenReaderAnnouncement.value = '已停止本轮讲解回复，你可以修改后继续讲或返回普通答疑。'
    ElMessage.info('已停止本轮回复，仍留在当前讲解中。')
  } catch {
    if (run !== teachBackRunSeq || generation() !== gen || authStore.user?.id !== userId || currentConversationId.value !== cid) return
    teachBackErrorNotice.value = '停止状态暂未确认，请先查看最新记录。'
    ElMessage.warning('停止状态暂未确认，请先查看最新记录。')
    void refreshTeachBackSummary(cid)
  } finally {
    if (run === teachBackRunSeq) {
      teachBackStopping.value = false
      void loadChatModels().catch(console.error)
    }
  }
}

async function runTeachBackTurn(options: {
  resumeRequestId?: string
  retryOf?: string
  frozenCandidate?: TeachBackRetryCandidate
} = {}) {
  const cid = currentConversationId.value
  const tb = teachBack.value
  if (!cid || !tb || !tb.episode_id) return
  if (teachBackSubmittedLock.value || teachBackSending.value) return

  const isResume = Boolean(options.resumeRequestId)
  const modelKey = options.frozenCandidate?.llmModel ?? selectedModel.value?.key ?? ''
  const explicitModel = options.frozenCandidate?.explicitModel ?? Boolean(chosenModel.value)
  const deepReasoning = options.frozenCandidate?.deepReasoning ?? (form.deepReasoning && canUseDeepReasoning.value)
  const message = isResume
    ? ''
    : (options.frozenCandidate?.message ?? teachBackInput.value.trim())

  if (!isResume && (!message || !modelKey || !tb.available)) return

  const gen = generation()
  const userId = authStore.user?.id
  const episodeId = tb.episode_id
  const anchorMessageId = tb.anchor_message_id ?? teachBackAnchorMessage.value?.id ?? 0
  const target: TeachBackTarget = tb.target ?? 'reason'
  const expectedVersion = tb.version
  const draftKey = buildTeachBackDraftKey(userId, form.subject, cid, episodeId)
  const requestId = options.resumeRequestId || (
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? `tb-${crypto.randomUUID()}`
      : `tb-${Date.now()}-${Math.random().toString(16).slice(2)}`
  )
  const runSeq = ++teachBackRunSeq
  const controller = new AbortController()
  teachBackAbortController = controller
  teachBackSubmittedLock.value = true
  teachBackSending.value = true
  teachBackErrorNotice.value = ''
  teachBackLocalPrompt.value = null
  teachBackRetryCandidate.value = null
  teachBackCompletedBanner.value = null

  const submittedRawInput = teachBackInput.value
  if (!isResume) {
    hydratingTeachBackDraft = true
    teachBackInput.value = ''
    hydratingTeachBackDraft = false
  }

  teachBackActiveRequest.value = {
    requestId,
    conversationId: cid,
    episodeId,
    anchorMessageId,
    target,
    message: isResume ? '' : message,
  }
  saveTeachBackPending(userId, { requestId, conversationId: cid, episodeId, expectedVersion })
  screenReaderAnnouncement.value = isResume ? '正在找回刚才的回复。' : '我在听。'
  followLatest.value = true
  queueScrollToBottom()

  let doneHandled = false
  const isCurrentRun = () => (
    !controller.signal.aborted
    && teachBackAbortController === controller
    && runSeq === teachBackRunSeq
    && generation() === gen
    && authStore.user?.id === userId
    && currentConversationId.value === cid
  )

  try {
    await streamTeachBack(
      cid,
      {
        episode_id: episodeId,
        expected_version: expectedVersion,
        request_id: requestId,
        message,
        llm_model: modelKey,
        explicit_model: explicitModel,
        deep_reasoning: deepReasoning,
        ...(options.retryOf ? { retry_of: options.retryOf } : {}),
      },
      ({ event, data }) => {
        if (!isCurrentRun() || !teachBack.value) return
        if (event === 'restart') {
          return
        }
        if (isStaleTeachBackEvent({
          expectedConversationId: cid,
          expectedEpisodeId: episodeId,
          expectedRequestId: requestId,
          currentVersion: teachBack.value.version,
          data,
        })) {
          return
        }
        if (event === 'meta') {
          const nextVersion = typeof data.version === 'number' ? data.version : teachBack.value.version
          const nextMode = normalizeTeachBackMode(data.mode, 'checking')
          teachBack.value = {
            ...teachBack.value,
            version: nextVersion,
            mode: nextMode,
            pending: true,
            pending_request_id: requestId,
          }
          saveTeachBackPending(userId, { requestId, conversationId: cid, episodeId, expectedVersion: nextVersion })
          return
        }
        if (event === 'done') {
          if (doneHandled) return
          doneHandled = true
          const content = typeof data.content === 'string' ? data.content : ''
          const nextVersion = typeof data.version === 'number' ? data.version : teachBack.value.version
          const nextMode = normalizeTeachBackMode(data.mode, 'ordinary')
          const existingTurns = teachBack.value.turns.slice()
          const completedTurn: TeachBackTurn = {
            request_id: requestId,
            episode_id: episodeId,
            anchor_message_id: anchorMessageId,
            target,
            message: message || teachBackActiveRequest.value?.message || '',
            content,
            status: 'completed',
            explained: data.explained === true,
          }
          const existingIdx = existingTurns.findIndex((item) => item.request_id === requestId)
          if (existingIdx >= 0) {
            existingTurns[existingIdx] = {
              ...existingTurns[existingIdx],
              ...completedTurn,
              message: completedTurn.message || existingTurns[existingIdx].message,
            }
          } else {
            existingTurns.push(completedTurn)
          }

          const finishedEpisode = nextMode === 'ordinary'
          teachBack.value = {
            ...teachBack.value,
            version: nextVersion,
            mode: nextMode,
            pending: false,
            pending_request_id: null,
            episode_id: finishedEpisode ? null : episodeId,
            anchor_message_id: finishedEpisode ? null : anchorMessageId,
            target: finishedEpisode ? null : target,
            turns: existingTurns,
          }
          teachBackActiveRequest.value = null
          saveTeachBackPending(userId, null)
          if (!isResume && !teachBackInput.value.trim()) {
            clearTeachBackDraft(draftKey)
          }
          if (finishedEpisode) {
            const expanded = new Set(teachBackExpandedEpisodes.value)
            expanded.add(episodeId)
            teachBackExpandedEpisodes.value = expanded
            teachBackCompletedBanner.value = {
              episodeId,
              text: completedTurn.explained ? '这一步已讲完，已回到普通答疑。' : '已回到普通答疑。',
            }
            focusOrdinaryTextarea()
          } else {
            focusTeachBackTextarea()
          }
          if (!announcedTeachBackRequests.has(requestId) && content) {
            announcedTeachBackRequests.add(requestId)
            screenReaderAnnouncement.value = completedTurn.explained
              ? `讲解已完成：${content}`
              : `AI 同学回应：${content}`
          }
          followLatest.value = true
          queueScrollToBottom()
          void loadChatModels().catch(console.error)
          if (isResume) {
            void refreshTeachBackSummary(cid)
          }
        }
      },
      { signal: controller.signal, retryAttempts: 2, retryDelayMs: 1200, resumeRequestId: options.resumeRequestId },
    )
    if (!isCurrentRun() || doneHandled) return
    throw new Error('SSE stream interrupted before completion')
  } catch (error) {
    if (!isCurrentRun() || doneHandled) return
    if (error instanceof DOMException && error.name === 'AbortError') return

    const parsed = extractTeachBackApiError(error)
    teachBackActiveRequest.value = null

    if (!isResume && !teachBackInput.value.trim() && submittedRawInput) {
      hydratingTeachBackDraft = true
      teachBackInput.value = submittedRawInput
      hydratingTeachBackDraft = false
      teachBackStorageRestricted.value = !saveTeachBackDraftInPage(draftKey, submittedRawInput)
    }

    if (parsed.status === 404 && !isResume && !parsed.code) {
      teachBackUnsupported.value = true
      saveTeachBackPending(userId, null)
      ElMessage.info('当前服务暂未开放反向讲解，你的普通草稿仍在。')
      return
    }
    if (parsed.status === 405) {
      teachBackUnsupported.value = true
      saveTeachBackPending(userId, null)
      ElMessage.info('当前服务暂未开放反向讲解，你的普通草稿仍在。')
      return
    }

    if (parsed.status !== null) {
      saveTeachBackPending(userId, null)
    }

    if (error instanceof ChatGenerationInProgressError) {
      activeReplyConflict.value = {
        requestId: error.activeRequestId,
        resend: async () => {
          await refreshTeachBackSummary(cid)
        },
      }
      Object.assign(activeReply, { content: '', assets: [], error: '', viewing: false, finished: false })
      activeReplyDialog.value = true
      screenReaderAnnouncement.value = '上一条回复仍在生成，草稿已保留。'
      return
    }

    if (teachBack.value?.pending || parsed.code === 'teach_back_disabled'
      || parsed.code === 'teach_back_stale' || parsed.code === 'request_conflict'
      || parsed.code === 'quota_settlement_unconfirmed' || parsed.code === 'chat_resume_not_found'
      || parsed.code === 'chat_replay_unavailable') {
      await refreshTeachBackSummary(cid)
      if (!isCurrentRun()) return
    }

    if (
      !isResume
      && !options.retryOf
      && error instanceof StreamResponseError
      && error.retryAllowed
      && parsed.code !== 'teach_back_unverified'
      && parsed.code !== 'quota_settlement_unconfirmed'
    ) {
      teachBackRetryCandidate.value = {
        failedRequestId: requestId,
        conversationId: cid,
        episodeId,
        expectedVersion: teachBack.value?.version ?? expectedVersion,
        message,
        llmModel: modelKey,
        explicitModel,
        deepReasoning,
        target,
      }
    }

    const msg = teachBackFailureMessage(error)
    teachBackErrorNotice.value = msg
    screenReaderAnnouncement.value = msg
    ElMessage.error(msg)
    if (parsed.code === 'llm_quota_exhausted' || parsed.code === 'llm_quota_unavailable'
      || parsed.code === 'selected_model_unavailable' || parsed.status === 422) {
      void loadChatModels().catch(console.error)
      void refreshChatModelStatuses()
    }
  } finally {
    if (teachBackAbortController === controller) {
      teachBackAbortController = null
      teachBackSending.value = false
      teachBackSubmittedLock.value = false
    }
  }
}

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
  if (restored) ElMessage.info('已回到上次的问题，可以继续追问。')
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
  try { await ensureAssetUrl(attachment) } catch { ElMessage.error('图片暂时无法加载，请检查网络后重试。') }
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
  roleId: number | null
  retryWithoutRole?: boolean
  userMessageId?: number
  resendAllowed?: boolean
  questionInputOrigin?: QuestionInputOrigin | null
}
interface RetryRoleCheckState {
  originalRoleId: number | null
  originalRoleDisplayName: string | null
  roleRetryStatus: ChatRetryRoleStatus
}
const submittedDraft = shallowRef<SubmittedDraft | null>(null)
const retryMessageId = ref<number | null>(null)
const retryRoleCheck = ref<RetryRoleCheckState | null>(null)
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
  // User typing in the composer cancels any in-flight profile locate navigation so the draft is preserved.
  if (locatingFromProfile && value.trim()) {
    invalidateConversationNavigation()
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
  retryRoleCheck.value = null
  let draft: SubmittedDraft | null = null
  try {
    const stored = JSON.parse(readDraftStorageValue(`${storageKey}:submission`) || 'null')
    if (typeof stored?.requestId === 'string' && stored.requestId.length > 0
      && stored.requestId.length <= 64 && typeof stored.text === 'string'
      && (stored.imageMessageId === null || (Number.isInteger(stored.imageMessageId) && stored.imageMessageId >= 0))) {
      draft = {
        ...stored,
        roleId: typeof stored.roleId === 'number' && Number.isSafeInteger(stored.roleId) && stored.roleId > 0
          ? stored.roleId
          : null,
        retryWithoutRole: false,
        questionInputOrigin: isValidQuestionInputOrigin(stored.questionInputOrigin)
          ? stored.questionInputOrigin
          : null,
      }
    }
  } catch { /* Older or invalid storage. */ }
  submittedDraft.value = draft
  void restoreDraftImage(storageKey).then(async () => {
    if (!draft?.requestId || submittedDraft.value !== draft || !matchesSubmittedDraft.value
      || !draft.conversationId || draft.conversationId !== currentConversationId.value
      || storageKey !== buildDraftStorageKey()) return
    try {
      const data = await retryCheckChat(draft.requestId, {
        conversation_id: draft.conversationId,
        message: draft.text,
        image_message_id: draft.imageMessageId,
      })
      if (submittedDraft.value === draft && storageKey === buildDraftStorageKey()) {
        retryMessageId.value = data.user_message_id
        retryRoleCheck.value = {
          originalRoleId: data.original_role_id,
          originalRoleDisplayName: data.original_role_display_name,
          roleRetryStatus: data.role_retry_status,
        }
      }
    } catch { /* Keep the original draft and require an edit for a new question. */ }
  })
}

function rememberDraftSubmission(storageKey: string, pending: PendingChat, resendAllowed = false) {
  const draft: SubmittedDraft = {
    requestId: pending.requestId,
    conversationId: pending.conversationId,
    text: pending.message,
    imageMessageId: pending.hadImage ? pending.userMessageId ?? 0 : null,
    roleId: pending.roleId,
    userMessageId: pending.userMessageId,
    resendAllowed,
    questionInputOrigin: isValidQuestionInputOrigin(pending.questionInputOrigin)
      ? pending.questionInputOrigin
      : null,
  }
  retryMessageId.value = null
  retryRoleCheck.value = null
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
    const { data } = await api.get<Blob>(`/chat/attachments/${attachmentId}`, {
      responseType: 'blob',
      skipAuthRedirect: true,
    })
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
  if (pointer.conversation_id && (conversations.value.some((item) => item.id === pointer.conversation_id)
    || currentTeachBackExit(buildTeachBackExitKey(authStore.user?.id, pointer.conversation_id)))) {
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
  retryRoleCheck.value = null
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
  scrollToBottom()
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
  const input = messageInputRef.value?.$el?.querySelector('textarea')
  if (input?.value === form.message) return readFormulaSelection(input)
}

async function restoreComposerSelection(selection: FormulaSelection) {
  const draftKey = buildDraftStorageKey()
  await nextTick()
  const input = messageInputRef.value?.$el?.querySelector('textarea')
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
  if (sending.value || teachBackSending.value || (model && modelProblem(model, true))) return
  if (selectedModel.value?.key !== (model ?? defaultModel.value)?.key) form.deepReasoning = false
  chosenModel.value = model
  if (model) {
    writeDraftStorageValue(modelChoiceStorageKey(), JSON.stringify({ key: model.key, name: model.name }))
  } else {
    removeDraftStorageValue(modelChoiceStorageKey())
    teachBackDefaultModelSnapshot.value = defaultModel.value?.key ?? null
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

function preferredRoleStorage() {
  try {
    return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined'
      ? window.localStorage
      : null
  } catch {
    return null
  }
}

function assistantBubbleAttribution(item: ChatMessageRead): {
  label: string
  disclosure: string | null
  isPartner: boolean
} {
  const snapshot = item.agent_role_snapshot
  if (isRoleSnapshotApplied(snapshot)) {
    const name = snapshot?.display_name?.trim() || '导师'
    const emoji = snapshot?.emoji?.trim()
    return {
      label: emoji ? `${emoji} ${name}` : name,
      disclosure: snapshot?.disclosure?.trim() || null,
      isPartner: true,
    }
  }
  return {
    label: '导师',
    disclosure: null,
    isPartner: false,
  }
}

function openRolePicker() {
  if (sending.value || !showRoleTrigger.value) return
  rolePickerOpen.value = true
}

function chooseAgentRole(roleId: number | null, options: { persist?: boolean } = {}) {
  if (sending.value || teachBackActive.value || teachBackPickerOpen.value || teachBackExitBlocksSend.value) return
  if (roleId !== null && !agentRoles.value.some((item) => item.id === roleId)) {
    roleId = null
  }
  form.roleId = roleId
  if (options.persist !== false && form.subject) {
    setPreferredRole(preferredRoleStorage(), authStore.user?.id, form.subject, roleId)
  }
  rolePickerOpen.value = false
  const chosen = roleId === null ? null : agentRoles.value.find((item) => item.id === roleId)
  screenReaderAnnouncement.value = chosen
    ? `已切换答疑搭档为 ${chosen.display_name}`
    : '已切回标准导师'
}

function startNewQuestionWithStandardTutor() {
  if (sending.value || teachBackSending.value || resolveSubmitting.value) return
  startNewConversation({ subject: form.subject, forceStandardRole: true })
}

async function loadAgentRoles(
  subject = form.subject,
  options: { mode?: 'new_or_refresh' | 'existing_conversation' | 'refresh_only'; forceStandard?: boolean } = {},
) {
  const reqSeq = ++agentRolesRequestSeq
  const mode = options.mode ?? 'new_or_refresh'
  if (!subject) {
    agentRoles.value = []
    form.roleId = null
    return
  }
  try {
    const data = await fetchEnabledAgentRoles(subject)
    if (reqSeq !== agentRolesRequestSeq || subject !== form.subject) return
    agentRoles.value = data
    if (options.forceStandard) {
      form.roleId = null
      return
    }
    if (mode === 'existing_conversation') {
      form.roleId = resolveRoleForExistingConversation(messages.value, data)
      return
    }
    if (mode === 'refresh_only') {
      if (form.roleId !== null && !data.some((item) => item.id === form.roleId)) {
        clearPreferredRoleSubject(preferredRoleStorage(), authStore.user?.id, subject)
        form.roleId = null
      }
      return
    }
    const resolved = resolveRoleForNewSession(
      preferredRoleStorage(),
      authStore.user?.id,
      subject,
      data,
      true,
    )
    form.roleId = resolved.roleId
    if (resolved.fallbackReason === 'unavailable') {
      ElMessage.info('原选答疑搭档当前不可用，本次已切回标准导师。')
    }
  } catch (error) {
    console.error(error)
    if (reqSeq !== agentRolesRequestSeq || subject !== form.subject) return
    agentRoles.value = []
    if (options.forceStandard || mode === 'existing_conversation') {
      form.roleId = null
      return
    }
    const resolved = resolveRoleForNewSession(
      preferredRoleStorage(),
      authStore.user?.id,
      subject,
      [],
      false,
    )
    form.roleId = resolved.roleId
    if (resolved.fallbackReason === 'network') {
      ElMessage.info('答疑搭档列表暂时加载失败，本轮将使用标准导师。')
    }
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

async function openConversation(
  id: number,
  options: { fromProfileLocate?: boolean; silentError?: boolean } = {},
): Promise<boolean> {
  const ticket = ++conversationNavigationTicket
  conversationLoadController?.abort()
  const controller = new AbortController()
  conversationLoadController = controller
  locatingFromProfile = Boolean(options.fromProfileLocate)
  followLatest.value = true
  locatedMessageId.value = null
  const openSeq = ++openConversationSeq
  const gen = generation()
  const userId = authStore.user?.id
  const endHistoryTrace = beginHistoryOpenTrace()
  try {
    const { data } = await api.get<ChatConversationRead>(`/chat/history/${id}`, {
      signal: controller.signal,
    })
    if (
      ticket !== conversationNavigationTicket
      || controller.signal.aborted
      || openSeq !== openConversationSeq
      || generation() !== gen
      || authStore.user?.id !== userId
    ) {
      return false
    }
    if (options.fromProfileLocate && (sending.value || form.message.trim())) {
      ElMessage.info('已保留你当前的草稿或正在进行的答疑，未覆盖为历史定位对话。')
      return false
    }
    resetMaterial()
    resetTeachBackState({ clearSummary: true })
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
      agent_role_snapshot: normalizeAgentRoleSnapshot(item.agent_role_snapshot),
    }))
    showTeachBackSummary(id, data.teach_back ?? null)
    if (data.has_integration_context && data.subject === '物理') await loadMaterial(id)
    if (ticket !== conversationNavigationTicket) return false
    loadDraftForCurrentContext()
    if (teachBackActive.value && teachBack.value) {
      teachBackDefaultModelSnapshot.value = defaultModel.value?.key ?? null
      loadTeachBackDraftForCurrentEpisode()
      const savedPending = readTeachBackPending(authStore.user?.id)
      const pendingRequestId = teachBack.value.pending && teachBack.value.pending_request_id
        ? teachBack.value.pending_request_id
        : (savedPending && savedPending.conversationId === id && savedPending.episodeId === teachBack.value.episode_id
            ? savedPending.requestId
            : null)
      if (pendingRequestId) {
        void resumeTeachBackTurn(pendingRequestId)
      }
    } else if (teachBack.value) {
      const savedPending = readTeachBackPending(authStore.user?.id)
      if (savedPending && savedPending.conversationId === id) {
        saveTeachBackPending(authStore.user?.id, null)
      }
    }
    await loadAgentRoles(data.subject, { mode: 'existing_conversation' })
    if (ticket !== conversationNavigationTicket) return false
    await preloadMessageAttachments(messages.value)
    if (ticket !== conversationNavigationTicket) return false
    resetRecommendations()
    historyOpen.value = false
    queueScrollToBottom()
    return true
  } catch (error) {
    if (ticket !== conversationNavigationTicket || controller.signal.aborted) {
      return false
    }
    console.error(error)
    if (!options.silentError) {
      ElMessage.error('这条学习记录暂时无法打开，请刷新记录后重试。')
    }
    return false
  } finally {
    endHistoryTrace()
    if (conversationLoadController === controller) {
      conversationLoadController = null
    }
    if (ticket === conversationNavigationTicket) {
      locatingFromProfile = false
    }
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
  if (!currentConversationId.value || currentConversationResolved.value || sending.value || teachBackSending.value) {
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
    if (data.resolved) resetTeachBackState({ clearSummary: false })
    resolveReflection.value = ''
    resolveDialogVisible.value = false
    if (data.incentive?.points_awarded) {
      ElMessage.success(`完成思考，成长积分 +${data.incentive.points_awarded}`)
    } else {
      ElMessage.success('已完成本次思考')
    }
    await loadIncentiveSummary()
    try {
      await loadConversations()
    } catch (refreshError) {
      console.error(refreshError)
      ElMessage.warning('完成状态已保存，但学习记录暂未刷新。稍后打开历史记录时可再试。')
    }
  } catch (error) {
    console.error(error)
    ElMessage.error('暂时无法完成本次思考，请稍后重试。你的反思内容仍保留在这里。')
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
    ElMessage.success('已恢复为继续思考')
    try {
      await loadConversations()
    } catch (refreshError) {
      console.error(refreshError)
      ElMessage.warning('恢复状态已保存，但学习记录暂未刷新。稍后打开历史记录时可再试。')
    }
  } catch (error) {
    console.error(error)
    ElMessage.error('暂时无法恢复这次思考，请稍后重试。')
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

function startNewConversation(options: { subject?: string; forceStandardRole?: boolean } = {}): boolean {
  if (activeConversationLimitReached.value) {
    ElMessage.warning(`${CONVERSATION_LIMIT_MESSAGE}，再新建。`)
    historyOpen.value = true
    showArchived.value = false
    return false
  }
  invalidateConversationNavigation()
  followLatest.value = true
  locatedMessageId.value = null
  profileReturnSubject.value = null
  resetMaterial()
  resetTeachBackState({ clearSummary: true })
  leaveEntry()
  currentConversationId.value = null
  rememberCurrentConversation(null)
  currentConversationResolved.value = false
  messages.value = []
  stoppedQuestion.value = null
  guidanceStage.value = 'initial_guidance'
  form.subject = options.subject ?? (selectedSubject.value?.name || chatSubjects.value[0]?.name || '')
  previousSubject.value = form.subject
  if (options.forceStandardRole) {
    form.roleId = null
  }
  resetPendingImage()
  clearLocalAttachmentUrls()
  resetRecommendations()
  historyOpen.value = false
  loadDraftForCurrentContext()
  void loadAgentRoles(form.subject, options.forceStandardRole ? { forceStandard: true } : { mode: 'new_or_refresh' })
  queueScrollToBottom()
  return true
}

function applyStarterPrompt(prompt: string) {
  form.message = prompt
  void nextTick(() => {
    const root = messageInputRef.value?.$el || document.querySelector<HTMLElement>('.chat-message-input')
    root?.querySelector<HTMLTextAreaElement>('textarea')?.focus()
  })
}

function handleSessionMenuCommand(command: string) {
  if (command === 'guide') {
    openQuickGuide?.()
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
    ElMessage.error('置顶设置未保存，请稍后重试')
  } finally {
    const pending = new Set(pinningConversationIds.value)
    pending.delete(item.id)
    pinningConversationIds.value = pending
  }
}

async function toggleConversationArchive(item: ConversationSummary) {
  if (sending.value || teachBackSending.value || archivingConversationIds.value.has(item.id)) return
  if (item.is_archived && activeConversationLimitReached.value) {
    ElMessage.warning(`${CONVERSATION_LIMIT_MESSAGE}，再恢复这个对话。`)
    return
  }
  archivingConversationIds.value = new Set(archivingConversationIds.value).add(item.id)
  try {
    const { data } = await api.patch<ChatConversationRead>(`/chat/${item.id}/archive`, { is_archived: !item.is_archived })
    item.is_archived = data.is_archived
    if (item.id === currentConversationId.value) {
      rememberCurrentConversation(data.is_archived ? null : item.id)
      if (data.is_archived) resetTeachBackState({ clearSummary: false })
    }
    ElMessage.success(data.is_archived ? '对话已归档，可在“已归档”中查看和恢复' : '对话已恢复到历史记录')
  } catch (error) {
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
    const detailMessage = typeof detail === 'string'
      ? detail
      : (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string'
          ? (detail as { message: string }).message
          : '')
    ElMessage.error(detailMessage || '归档设置未保存，请稍后重试')
  } finally {
    const pending = new Set(archivingConversationIds.value)
    pending.delete(item.id)
    archivingConversationIds.value = pending
  }
}

async function deleteConversation(item: ConversationSummary) {
  if (sending.value || teachBackSending.value || deletingConversationIds.value.has(item.id)) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除“${conversationTopic(item)}”吗？删除后该对话记录将不再显示。`,
      '删除对话',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }

  deletingConversationIds.value = new Set(deletingConversationIds.value).add(item.id)
  try {
    await api.delete(`/chat/${item.id}`)
    removeDraft(buildDraftStorageKey(item.subject, item.id))
    volatileTeachBackExits.delete(buildTeachBackExitKey(authStore.user?.id, item.id))
    clearTeachBackStorageForConversation(authStore.user?.id, item.id)
    for (const key of volatileTeachBackDrafts.keys()) {
      if (key.includes(`:conversation-${item.id}:`)) volatileTeachBackDrafts.delete(key)
    }
    conversations.value = conversations.value.filter((conversation) => conversation.id !== item.id)
    if (currentConversationId.value === item.id) {
      startNewConversation({ subject: form.subject })
    }
    await loadConversations()
    ElMessage.success('对话已删除')
  } catch {
    ElMessage.error('对话删除失败，请稍后重试')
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
    await loadAgentRoles(nextSubject, { mode: 'new_or_refresh' })
    loadDraftForCurrentContext()
    return
  }

  try {
    await ElMessageBox.confirm(
      '切换学科建议新建对话，避免不同学科上下文混在一起。',
      '新建对话',
      {
        confirmButtonText: '新建对话',
        cancelButtonText: '留在当前对话',
        type: 'warning',
      },
    )
    if (!startNewConversation({ subject: nextSubject })) {
      form.subject = oldSubject
      await loadAgentRoles(oldSubject, { mode: 'existing_conversation' })
      loadDraftForCurrentContext()
      return
    }
    await loadAgentRoles(nextSubject, { mode: 'new_or_refresh' })
  } catch {
    form.subject = oldSubject
    await loadAgentRoles(oldSubject, { mode: 'existing_conversation' })
    loadDraftForCurrentContext()
  }
}

interface PendingChat {
  requestId: string
  subject: string
  message: string
  conversationId: number | null
  historyLength: number
  deepReasoning: boolean
  roleId: number | null
  modelKey?: string | null
  editMessageId?: number | null
  hadImage?: boolean
  userMessageId?: number
  questionInputOrigin?: QuestionInputOrigin | null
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
    if (pending) {
      // Avoid persisting optional questionInputOrigin in localStorage resume pointer.
      const { questionInputOrigin: _origin, ...persistable } = pending
      window.localStorage.setItem(pendingChatKey(), JSON.stringify(persistable))
    } else {
      window.localStorage.removeItem(pendingChatKey())
    }
  } catch { /* A restricted WebView may disable storage. */ }
}

async function restorePendingChat(): Promise<boolean> {
  let pending: PendingChat | null = null
  try { pending = JSON.parse(window.localStorage.getItem(pendingChatKey()) || 'null') } catch { /* No saved request. */ }
  if (!pending || typeof pending.requestId !== 'string' || typeof pending.message !== 'string'
    || typeof pending.subject !== 'string' || !Number.isInteger(pending.historyLength) || pending.historyLength < 0) return false
  pending = {
    ...pending,
    roleId: typeof pending.roleId === 'number' && Number.isSafeInteger(pending.roleId) && pending.roleId > 0
      ? pending.roleId
      : null,
  }
  let recoveredAttachment: ChatMessageAttachment | null = null
  if (pending.conversationId) {
    if (!await openConversation(pending.conversationId)) return false
    if (teachBackExitBlocksSend.value) return true
    recoveredAttachment = messages.value.find(item => item.role === 'user' && item.id === pending.userMessageId)?.attachment ?? null
    messages.value = messages.value.slice(0, pending.historyLength)
  }
  form.subject = pending.subject
  previousSubject.value = pending.subject
  ElMessage.info('正在恢复上次的回答，离开页面不会中断后台生成。')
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
    ElMessage.info('已停止本次生成')
  } catch {
    ElMessage.warning('停止请求或回复状态暂未确认，请在学习记录中查看。')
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
      ElMessage.warning(qualityWarning)
    })
    openCropDialog(prepared.file)
  } catch (error) {
    console.error(error)
    ElMessage.error(safeImageFailureMessage(error, '图片处理失败，请重试'))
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
    ElMessage.error(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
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
    ElMessage.success('已按旋转后的原图准备上传')
  } catch (error) {
    console.error(error)
    ElMessage.error(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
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
    ElMessage.success('已裁剪图片，将上传选中区域')
  } catch (error) {
    console.error(error)
    ElMessage.error(safeImageFailureMessage(error, '图片裁剪失败，请重试'))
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

function handlePreviewImageError() {
  const attachment = previewAttachment.value
  if (attachment && !isLocalPreviewUrl(attachment.url)) markAssetFailed(attachment)
  imagePreviewError.value = '图片加载失败，请重试'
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
        ElMessage.info('请先发送至少一条消息，再按当前问答上下文推荐题目')
      }
      recommendationLoading.value = false
      return
    }
    if (recommendationMode.value === 'keyword' && recommendationKeyword.value.trim().length < 2) {
      if (!options.silent) {
        ElMessage.info('请输入至少 2 个字的关键词')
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
        ElMessage.info(recommendationError.value)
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
      ElMessage.error(recommendationError.value)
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
  ElMessage.success('题目已带入输入框，可继续追问')
}

function normalizeSuggestedReplyOptions(value: unknown): Array<{ text: string; optionIndex: number }> {
  if (!Array.isArray(value)) {
    return []
  }
  const replies: Array<{ text: string; optionIndex: number }> = []
  const seen = new Set<string>()
  value.forEach((item, index) => {
    const reply = String(item || '').trim()
    if (!reply || seen.has(reply)) {
      return
    }
    replies.push({ text: reply, optionIndex: index })
    seen.add(reply)
  })
  return replies.slice(0, 3)
}

function normalizeSuggestedReplies(value: unknown): string[] {
  return normalizeSuggestedReplyOptions(value).map((item) => item.text)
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
    && !teachBackActive.value
    && !teachBackPickerOpen.value
    && Boolean(selectedSubject.value)
    && !form.message.trim() && !pendingImageFile.value && !composerLocked.value
    && normalizeSuggestedReplies(item.suggested_replies).length > 0
}

async function sendSuggestedReply(reply: string, assistantMessageId?: number, optionIndex?: number) {
  const message = reply.trim()
  if (!message || sending.value || composerLocked.value || form.message.trim() || pendingImageFile.value) {
    return
  }
  const candidateOrigin: QuestionInputOrigin | null = authStore.user?.role === 'student'
    && typeof assistantMessageId === 'number'
    && typeof optionIndex === 'number'
    ? {
        assistant_message_id: assistantMessageId,
        option_index: optionIndex,
      }
    : null
  const origin = isValidQuestionInputOrigin(candidateOrigin) ? candidateOrigin : null
  clearActiveSuggestedReplies()
  form.message = message
  await nextTick()
  if (matchesSubmittedDraft.value) return
  await runMessage(undefined, null, undefined, undefined, origin)
}

async function sendMessage() {
  if (matchesSubmittedDraft.value) return
  await runMessage()
}

async function confirmRetryWithoutRole(displayName?: string | null): Promise<boolean> {
  const roleLabel = displayName ? `「${displayName}」` : '原答疑搭档'
  try {
    await ElMessageBox.confirm(
      `${roleLabel}已停用或变更，是否改用「标准导师」继续重试？`,
      '原答疑搭档不可用',
      {
        confirmButtonText: '改用标准导师重试',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
    return true
  } catch {
    return false
  }
}

async function retryFailedQuestion(options: { forceWithoutRole?: boolean } = {}) {
  const draft = submittedDraft.value
  const question = latestFailedQuestion.value
  if (!draft || !question || !canRetryQuestion.value) return

  let retryWithoutRole = options.forceWithoutRole === true
  let frozenRoleId: number | null = retryWithoutRole ? null : draft.roleId
  if (!retryWithoutRole && retryRoleCheck.value) {
    if (retryRoleCheck.value.roleRetryStatus === 'unavailable') {
      const confirmed = await confirmRetryWithoutRole(retryRoleCheck.value.originalRoleDisplayName)
      if (!confirmed) return
      retryWithoutRole = true
      frozenRoleId = null
    } else {
      frozenRoleId = retryRoleCheck.value.originalRoleId
    }
  }

  messages.value.splice(messages.value.indexOf(question))
  await runMessage(undefined, question.attachment ?? null, undefined, {
    ...draft,
    roleId: frozenRoleId,
    retryWithoutRole,
    userMessageId: retryMessageId.value ?? undefined,
  })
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
  origin?: QuestionInputOrigin | null,
) {
  if (teachBackExitBlocksSend.value || (!recovery && (revision ? !canResendEditedQuestion.value : !canSend.value))) {
    return
  }
  invalidateConversationNavigation()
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
  const resolvedOrigin = revision
    ? null
    : (isValidQuestionInputOrigin(origin)
        ? origin
        : isValidQuestionInputOrigin(retry?.questionInputOrigin)
          ? retry.questionInputOrigin
          : null)
  const frozenRoleId: number | null = retry
    ? (retry.retryWithoutRole === true ? null : retry.roleId)
    : (recovery ? recovery.roleId : form.roleId)
  const pending: PendingChat = recovery ?? {
    requestId: typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `chat-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    subject: form.subject,
    message,
    conversationId: currentConversationId.value,
    historyLength: messages.value.length,
    deepReasoning: form.deepReasoning && canUseDeepReasoning.value,
    roleId: frozenRoleId,
    modelKey: chosenModel.value?.key ?? null,
    editMessageId: revision?.messageId,
    hadImage: Boolean(attachment),
    userMessageId: retry?.userMessageId,
    questionInputOrigin: resolvedOrigin,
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
  const userBubble: ChatMessageRead = messages.value[messages.value.length - 1]
  messages.value.push({
    role: 'assistant',
    content: '',
    assets: [],
    suggested_replies: [],
    deep_reasoning: pending.deepReasoning,
  })
  const assistantBubble: ChatMessageRead = messages.value[messages.value.length - 1]
  queueScrollToBottom()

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
        role_id: pending.roleId,
        ...(retry?.retryWithoutRole === true ? { retry_without_role: true } : {}),
        contextETag: contextETag.value,
        request_id: pending.requestId,
        retry_of: retry?.requestId,
        retry_image_message_id: retry?.imageMessageId || undefined,
        image: retry ? null : image,
        question_input_origin: isValidQuestionInputOrigin(pending.questionInputOrigin)
          ? pending.questionInputOrigin
          : undefined,
      },
      ({ event, data }) => {
        if (controller.signal.aborted || streamAbortController !== controller) return
        const bubbleActive = messages.value.includes(assistantBubble)
        if (event === 'meta') {
          if (bubbleActive) assistantBubble.deep_reasoning = data.deep_reasoning === true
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
          if (bubbleActive && 'agent_role_snapshot' in data) {
            assistantBubble.agent_role_snapshot = normalizeAgentRoleSnapshot(data.agent_role_snapshot)
          }
          const roleStatus = typeof data.role_status === 'string' ? data.role_status : 'none'
          if (
            pending.roleId !== null
            && ['unavailable', 'disabled', 'not_found', 'subject_mismatch', 'misconfigured'].includes(roleStatus)
          ) {
            if (form.roleId === pending.roleId) {
              form.roleId = null
              clearPreferredRoleSubject(preferredRoleStorage(), authStore.user?.id, form.subject)
            }
            if (!roleFallbackNotified) {
              roleFallbackNotified = true
              ElMessage.warning('所选答疑搭档当前不可用，已改用标准导师')
            }
            void loadAgentRoles(form.subject, { mode: 'refresh_only' })
          }
        }
        if (event === 'model_route' && data.fallback === true) {
          screenReaderAnnouncement.value = '默认答疑已改用备用模型。'
          ElMessage.info('默认答疑已改用备用模型。')
        }
        if (event === 'restart' && bubbleActive) {
          assistantBubble.content = ''
          assistantBubble.agent_role_snapshot = null
          assistantBubble.suggested_replies = []
          assistantBubble.reasoning_progress = ''
          assistantBubble.reasoning_elapsed = 0
          assistantBubble.reasoning_finished = false
          assistantBubble.learning_summary = ''
          queueScrollToBottom()
        }
        if (event === 'chunk' && bubbleActive && typeof data.content === 'string') {
          if (typeof data.hint_id === 'string') assistantBubble.hint_id = data.hint_id
          assistantBubble.content += assistantBubble.content ? data.content : data.content.replace(/^\s+/, '')
          queueScrollToBottom()
        }
        if (event === 'reasoning_progress' && bubbleActive && typeof data.summary === 'string') {
          assistantBubble.reasoning_progress = data.summary
          if (typeof data.elapsed_seconds === 'number') assistantBubble.reasoning_elapsed = data.elapsed_seconds
        }
        if (event === 'learning_summary' && bubbleActive && typeof data.content === 'string') {
          assistantBubble.learning_summary = data.content
        }
        if (event === 'done' && typeof data.content === 'string') {
          if (bubbleActive) {
            const last = assistantBubble
            if (Array.isArray(data.assets)) {
              last.assets = data.assets as KnowledgeAsset[]
              void preloadAssets(last.assets)
            }
            last.content = data.content
            if ('agent_role_snapshot' in data) {
              last.agent_role_snapshot = normalizeAgentRoleSnapshot(data.agent_role_snapshot)
            }
            if (typeof data.message_id === 'number') last.id = data.message_id
            if (typeof data.hint_id === 'string') last.hint_id = data.hint_id
            last.physics_resources = data.physics_resources === true
            if (typeof data.learning_summary === 'string') last.learning_summary = data.learning_summary
            if (last.deep_reasoning) {
              last.reasoning_finished = true
              last.reasoning_progress = '分析已完成，下面的回复会引导你继续思考。'
            }
            last.suggested_replies = normalizeSuggestedReplies(data.suggested_replies)
            queueScrollToBottom()
          }
          screenReaderAnnouncement.value = `学习助手回复完成：${data.content}`
          // The server persists the body before done. A newer request replaces
          // this controller, so late events cannot update its message or draft.
          bodyCompleted = true
          if (!revision) clearSubmittedDraft(submissionDraftKey)
          savePendingChat(null)
          if (messages.value.includes(userBubble)) {
            userBubble.delivery_status = 'completed'
            userBubble.failure_reason = null
            if (currentConversationId.value && userBubble.attachment && isLocalPreviewUrl(userBubble.attachment.url)) {
              const userIndex = messages.value.indexOf(userBubble)
              void syncSentAttachment(currentConversationId.value, userIndex, userBubble)
            }
          }
          sending.value = false
          void loadConversations().catch(console.error)
          void loadIncentiveSummary().catch(console.error)
          void loadChatModels().catch(console.error)
          if (currentConversationId.value && form.subject === '物理' && !material.value && !teachBackUnsupported.value) {
            void refreshTeachBackSummary(currentConversationId.value)
          }
          resetRecommendations()
        }
        if (event === 'suggested_replies' && bubbleActive && Array.isArray(data.suggested_replies)) {
          assistantBubble.suggested_replies = normalizeSuggestedReplies(data.suggested_replies)
        }
        if (event === 'incentive') {
          const grant = data as unknown as IncentiveGrant
          if (grant.points_awarded > 0) {
            ElMessage.success(`认真思考已记录，成长积分 +${grant.points_awarded}`)
          }
          if (grant.new_badges?.length) {
            ElMessage.success(`获得新徽章：${grant.new_badges.join('、')}`)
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
      ElMessage.warning('回复已经完成，但学习记录暂未刷新。稍后打开历史记录时可再试。')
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
    const retryRoleConflict = Boolean(
      retry
      && error instanceof StreamResponseError
      && error.status === 409
      && (error.code === 'chat_retry_role_unavailable' || error.code === 'chat_retry_role_mismatch'),
    )
    if (retryRoleConflict && retry && error instanceof StreamResponseError) {
      restoreSubmittedDraft(
        submissionDraftKey,
        draftText || retry.text,
        Boolean(pending.hadImage || image || recoveredAttachment),
        retry.userMessageId ?? pending.userMessageId,
      )
      rememberDraftSubmission(
        buildDraftStorageKey(),
        {
          ...pending,
          requestId: retry.requestId,
          roleId: error.originalRoleId ?? null,
          userMessageId: retry.userMessageId ?? pending.userMessageId,
        },
        false,
      )
      if (!pendingImageFile.value && (pending.hadImage || recoveredAttachment)) {
        void restoreDraftImage(buildDraftStorageKey())
      }
      const conflictUserId = retry.userMessageId ?? pending.userMessageId ?? null
      const failedUser = messages.value[pending.historyLength]
      if (failedUser?.role === 'user') {
        failedUser.id = conflictUserId ?? undefined
        failedUser.delivery_status = 'failed'
        failedUser.failure_reason = failureMessage
      }
      if (last?.role === 'assistant') {
        last.error = failureMessage
        last.suggested_replies = []
      }
      retryMessageId.value = conflictUserId
      retryRoleCheck.value = {
        originalRoleId: error.originalRoleId ?? null,
        originalRoleDisplayName: error.originalRoleDisplayName ?? null,
        roleRetryStatus: error.roleRetryStatus ?? (error.code === 'chat_retry_role_unavailable' ? 'unavailable' : 'none'),
      }
      sending.value = false
      if (streamAbortController === controller) {
        streamAbortController = null
        activeChatImage = null
      }
      if (error.code === 'chat_retry_role_unavailable' || error.roleRetryStatus === 'unavailable') {
        void loadAgentRoles(form.subject, { mode: 'refresh_only' })
        const confirmed = await confirmRetryWithoutRole(error.originalRoleDisplayName)
        if (confirmed) {
          await retryFailedQuestion({ forceWithoutRole: true })
        }
      } else {
        ElMessage.warning(failureMessage || '重试需要使用原答疑搭档，已恢复原设置，请再次点击重试。')
      }
      return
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
        resend: () => runMessage(undefined, recoveredAttachment, revision, retry, form.message.trim() === message ? resolvedOrigin : null),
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
    ElMessage.error(failureMessage)
  } finally {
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
  window.removeEventListener('online', refreshUnconfirmedTeachBackStop)
  teachBackExitController?.abort()
  teachBackExitController = null
  closeActiveReplyPreview()
  document.removeEventListener('visibilitychange', refreshSubjectsOnFocus)
  if (modelStatusTimer) {
    window.clearInterval(modelStatusTimer)
    modelStatusTimer = null
  }
  // Leaving the page detaches this viewer; only the Stop button cancels the job.
  invalidateConversationNavigation()
  streamAbortController?.abort()
  streamAbortController = null
  teachBackAbortController?.abort()
  teachBackAbortController = null
  teachBackRunSeq += 1
  resetResolveDialog()
  resetCropDialog()
  resetPendingImage()
  clearLocalAttachmentUrls()
})

async function openLocatedConversationFromQuery(): Promise<boolean> {
  if (initialChat || authStore.user?.role !== 'student') return false
  const fromProfile = route.query.source === 'question_profile'
  const subjectHint = typeof route.query.subject === 'string' && route.query.subject.trim()
    ? route.query.subject.trim()
    : null
  if (fromProfile) {
    profileReturnSubject.value = subjectHint || form.subject || '物理'
  }
  const conversationId = parsePositiveIntQuery(route.query.conversation_id)
  if (!conversationId) return false
  if (sending.value || form.message.trim()) {
    ElMessage.info('当前有正在进行的答疑或未发送草稿，已保留当前界面，未切换到历史定位对话。')
    return false
  }
  const messageId = parsePositiveIntQuery(route.query.message_id)
  const locateTicketBefore = conversationNavigationTicket + 1
  const opened = await openConversation(conversationId, {
    fromProfileLocate: fromProfile,
    silentError: fromProfile,
  })
  if (!opened) {
    if (fromProfile && !sending.value && !form.message.trim() && conversationNavigationTicket === locateTicketBefore) {
      ElMessage.warning('无法定位到原对话，可能已被删除或暂时无法访问，不影响正常答疑。')
    }
    return false
  }
  if (messageId) {
    locatedMessageId.value = messageId
    await nextTick()
    requestAnimationFrame(() => {
      if (currentConversationId.value !== conversationId) return
      const targetEl = document.getElementById(`msg-${messageId}`)
      if (targetEl) {
        followLatest.value = false
        targetEl.setAttribute('tabindex', '-1')
        targetEl.scrollIntoView({ block: 'center', behavior: 'auto' })
        targetEl.focus({ preventScroll: true })
        screenReaderAnnouncement.value = '已定位到对应的历史提问消息。'
      } else if (fromProfile) {
        ElMessage.info('已打开对应对话，但未找到指定的历史消息，可继续正常查看或提问。')
      }
    })
  }
  return true
}

function returnToQuestionProfile() {
  const subject = profileReturnSubject.value || form.subject || '物理'
  profileReturnSubject.value = null
  locatedMessageId.value = null
  void router.push({ path: '/student/growth', query: { subject } })
}

watch(
  () => [route.query.conversation_id, route.query.message_id, route.query.source] as const,
  ([nextConv], [prevConv]) => {
    if (nextConv && nextConv !== prevConv && !initialChat) {
      void openLocatedConversationFromQuery()
    }
  },
)

onMounted(async () => {
  window.addEventListener('studyagent:freeze',freezeChat)
  window.addEventListener('studyagent:visible',recheckMaterial)
  window.addEventListener('online', refreshUnconfirmedTeachBackStop)
  restoreChatModelChoice()
  void refreshChatPermissionNotice()
  void loadNotifications()
  document.addEventListener('visibilitychange', refreshSubjectsOnFocus)
  await Promise.all([loadChatSubjects({ initial: true }), loadChatModels()])
  try {
    await loadConversations()
  } catch (error) {
    console.error(error)
    ElMessage.warning('学习记录暂时无法加载，不影响开始新的提问。')
  }
  let restoredPending = false
  if (initialChat) {
    restoredPending = await openConversation(initialChat)
    if (!restoredPending) { contextUnavailable.value = true; return }
    requestAnimationFrame(() => restorePosition(chatStreamRef.value))
  } else {
    const fromProfile = route.query.source === 'question_profile'
    const subjectHint = typeof route.query.subject === 'string' && route.query.subject.trim()
      ? route.query.subject.trim()
      : null
    if (fromProfile) {
      profileReturnSubject.value = subjectHint || form.subject || '物理'
    }
    // Always honor an active pending chat recovery before locating historical profile messages.
    const resumedPending = await restorePendingChat()
    if (resumedPending) {
      restoredPending = true
      if (fromProfile && parsePositiveIntQuery(route.query.conversation_id)) {
        ElMessage.info('当前有正在恢复的答疑，已保留你的当前答疑与草稿，未切换到历史定位对话。')
      }
    } else {
      restoredPending = await openLocatedConversationFromQuery()
    }
  }
  const restoredDraft = restoredPending || await restoreLatestDraftContext() || await restoreLastConversation()
  if (!restoredDraft) {
    loadDraftForCurrentContext()
  }
  await loadAgentRoles(
    form.subject,
    currentConversationId.value && messages.value.length > 0
      ? { mode: 'existing_conversation' }
      : { mode: 'new_or_refresh' },
  )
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
        <button v-else-if="profileReturnSubject" type="button" class="ghost-button campus-return" @click="returnToQuestionProfile">返回提问记录</button>
        <div class="study-session-heading">
          <div class="study-session-title-row">
            <h1>{{ sessionTitle }}</h1>
            <span class="study-stage-chip" :data-complete="currentConversationResolved">{{ sessionStageLabel }}</span>
          </div>
          <p>从你卡住的地方开始，我会用问题陪你找到下一步。</p>
        </div>
        <div class="study-session-tools">
          <div class="session-subject-control">
            <el-select
              :model-value="selectedSubject?.name ?? ''"
              class="session-subject-select"
              :disabled="sending || teachBackSending || resolveSubmitting || !chatSubjects.length"
              :loading="chatSubjectsLoading"
              placeholder="选择学科"
              aria-label="当前答疑学科"
              aria-describedby="session-subject-capability"
              @visible-change="(visible: boolean) => { if (visible) loadChatSubjects() }"
              @change="handleSubjectChange"
            >
              <el-option
                v-for="subject in chatSubjects"
                :key="subject.name"
                :label="subject.name"
                :value="subject.name"
              >
                <div class="subject-option-copy">
                  <strong>{{ subject.name }}</strong>
                  <span>{{ subjectCapabilityLabel(subject) }}</span>
                </div>
              </el-option>
            </el-select>
            <span id="session-subject-capability" class="session-subject-capability">
              {{ selectedSubject ? subjectCapabilityLabel(selectedSubject) : subjectUnavailableMessage }}
            </span>
            <button v-if="!chatSubjects.length && !chatSubjectsLoading" class="ghost-button" type="button" @click="loadChatSubjects()">
              刷新学科
            </button>
          </div>
          <el-dropdown
            :disabled="sending || teachBackSending || resolveSubmitting"
            trigger="click"
            placement="bottom-end"
            @command="handleSessionMenuCommand"
          >
            <button
              type="button"
              class="study-tool-button"
              :disabled="sending || teachBackSending || resolveSubmitting"
              aria-label="更多会话操作"
              aria-haspopup="menu"
            >
              更多
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="guide">
                  使用指南
                </el-dropdown-item>
                <el-dropdown-item v-if="showCompletionAction" command="resolve" divided>
                  <span class="resolve-menu-item">
                    <span>{{ currentConversationResolved ? '恢复继续思考' : '完成本次思考' }}</span>
                    <small>{{ currentConversationResolved ? '重新开启这段对话，可以继续追问' : '标记为已解决，可选写下关键思路' }}</small>
                  </span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <el-drawer v-model="noticesOpen" title="学校通知" size="min(520px, 100%)" append-to-body>
        <article v-for="notice in notifications" :key="notice.id" class="notification-article">
          <h3>{{ notice.title }}</h3>
          <div class="message-body notification-body" v-html="renderRichText(notice.content)"></div>
        </article>
        <p v-if="!notifications.length">暂无新通知。</p>
      </el-drawer>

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
        <CampusTrialNotice v-if="showCampusTrialNotice" />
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
            <button v-for="p in material.prompts" :key="p" class="ghost-button campus-return" @click="applyStarterPrompt(p)">{{ p }}</button>
          </template>
        </section>
        <section v-if="!messages.length && !material && !contextUnavailable" class="chat-empty-state" aria-labelledby="chat-empty-title">
          <div class="chat-empty-copy">
            <h2 id="chat-empty-title">从你已经想到的地方开始</h2>
            <p>可以发题目，也可以先说说你试过什么、具体卡在哪里。我不会直接给最终答案。</p>
          </div>
          <div v-if="showEmptyRoleQuickbar" class="chat-role-quickbar" aria-label="快捷选择答疑搭档">
            <span class="chat-role-quickbar__label">
              答疑搭档
              <span class="chat-role-pilot-badge">试行版</span>
            </span>
            <div class="chat-role-quickbar__items">
              <button
                type="button"
                class="chat-role-chip"
                :class="{ 'chat-role-chip--active': form.roleId === null }"
                :aria-pressed="form.roleId === null"
                @click="chooseAgentRole(null)"
              >
                🤖 标准导师
              </button>
              <button
                v-for="role in agentRoles"
                :key="role.id"
                type="button"
                class="chat-role-chip"
                :class="{ 'chat-role-chip--active': form.roleId === role.id }"
                :aria-pressed="form.roleId === role.id"
                @click="chooseAgentRole(role.id)"
              >
                {{ role.emoji ? `${role.emoji} ` : '' }}{{ role.display_name }}
              </button>
            </div>
          </div>
          <div class="starter-prompts" aria-label="起步示例">
            <button
              v-for="prompt in STARTER_PROMPTS"
              :key="prompt"
              type="button"
              class="starter-prompt"
              @click="applyStarterPrompt(prompt)"
            >
              {{ prompt }}
            </button>
          </div>
        </section>
        <div v-for="(item, index) in messages" :key="index" :class="['message-row', item.role]">
          <article
            :class="['bubble', item.role]"
            :aria-label="item.role === 'user' ? '你的消息' : `${assistantBubbleAttribution(item).label}回复`"
          >
            <div class="bubble-header">
              <span class="bubble-role">{{ item.role === 'user' ? '学生' : assistantBubbleAttribution(item).label }}</span>
              <span
                v-if="item.role === 'assistant' && assistantBubbleAttribution(item).disclosure"
                class="bubble-role-disclosure"
              >{{ assistantBubbleAttribution(item).disclosure }}</span>
            </div>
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
              class="message-body"
              :class="{ 'message-body--located': item.id && locatedMessageId === item.id }"
              :id="item.id ? 'msg-'+item.id : undefined"
              :data-hint-id="item.hint_id || undefined"
              v-html="renderMessageBody(item.content, item.assets || [])"
            ></div>
            <PhysicsLinks v-if="form.subject==='物理' && item.role==='assistant' && item.physics_resources && item.id && currentConversationId && !contextUnavailable && !currentConversationArchived" :key="item.id" :message="item.id" :conversation="currentConversationId" :scroll="scrollPosition" />
            <p
              v-if="messageDeliveryLabel(item)"
              :class="item.delivery_status === 'failed' ? 'chat-error' : 'composer-helper'"
              :role="item.delivery_status === 'failed' ? 'alert' : 'status'"
            >{{ messageDeliveryLabel(item) }}</p>
          </article>
          <div
            v-if="item.role === 'assistant' && item.id && episodesForAnchor(item.id).length"
            class="teach-back-episodes"
            aria-label="换我来讲记录"
          >
            <section
              v-for="group in episodesForAnchor(item.id)"
              :key="group.episodeId"
              class="teach-back-episode"
              :class="{ 'teach-back-episode--active': group.isActive }"
            >
              <button
                type="button"
                class="teach-back-episode__toggle"
                :aria-expanded="isEpisodeExpanded(group)"
                @click="toggleEpisodeExpanded(group.episodeId)"
              >
                <span>
                  {{ group.isActive ? '正在讲这一步' : (group.hasUnsettled ? '讲解记录（结算未确认）' : (group.turns.some(turn => turn.explained) ? '这一步已讲完' : '讲解记录')) }}
                  · {{ teachBackTargetLabel(group.target) }}
                </span>
                <span class="teach-back-episode__meta">
                  {{ group.turns.length ? `${group.turns.length} 轮` : '等你先讲' }} · {{ isEpisodeExpanded(group) ? '收起' : '展开回看' }}
                </span>
              </button>
              <div v-if="isEpisodeExpanded(group)" class="teach-back-episode__body">
                <p
                  v-if="group.isActive && !group.turns.length && !(teachBackActiveRequest && teachBackActiveRequest.episodeId === group.episodeId)"
                  class="teach-back-listening-hint"
                >
                  我来听。你先讲，讲到这一步就好。
                </p>
                <div
                  v-for="turn in group.turns"
                  :key="turn.request_id"
                  class="teach-back-turn"
                >
                  <article class="teach-back-bubble teach-back-bubble--student" aria-label="你的讲解">
                    <span class="teach-back-bubble__role">学生 · 我来讲</span>
                    <div class="message-body" v-html="renderMessageBody(turn.message)"></div>
                  </article>
                  <article class="teach-back-bubble teach-back-bubble--ai" aria-label="AI 同学回应">
                    <span class="teach-back-bubble__role">AI 同学</span>
                    <div class="message-body" v-html="renderMessageBody(turn.content)"></div>
                    <p v-if="turn.status === 'unsettled'" class="teach-back-bubble__unsettled" role="status">
                      回复已保存，额度结算未确认。请查看记录，暂勿重复提交。
                    </p>
                  </article>
                </div>
                <div
                  v-if="group.isActive && teachBackActiveRequest && teachBackActiveRequest.episodeId === group.episodeId"
                  class="teach-back-turn"
                >
                  <article v-if="teachBackActiveRequest.message" class="teach-back-bubble teach-back-bubble--student" aria-label="你的讲解">
                    <span class="teach-back-bubble__role">学生 · 我来讲</span>
                    <div class="message-body" v-html="renderMessageBody(teachBackActiveRequest.message)"></div>
                  </article>
                  <article class="teach-back-bubble teach-back-bubble--ai teach-back-bubble--waiting" aria-label="AI 同学正在听讲">
                    <span class="teach-back-bubble__role">AI 同学</span>
                    <p class="teach-back-listening-hint" role="status">我在听</p>
                  </article>
                </div>
                <p
                  v-if="teachBackCompletedBanner && teachBackCompletedBanner.episodeId === group.episodeId && !group.isActive && !group.hasUnsettled"
                  class="teach-back-listening-hint"
                  role="status"
                >
                  {{ teachBackCompletedBanner.text }}
                </p>
              </div>
            </section>
          </div>
          <div v-if="canShowTeachBackTrigger(index)" class="teach-back-trigger-row">
            <button
              :ref="setTeachBackTriggerRef"
              type="button"
              class="teach-back-trigger-btn"
              @click="openTeachBackPicker"
            >
              换我来讲
            </button>
          </div>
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
              v-for="option in normalizeSuggestedReplyOptions(item.suggested_replies)"
              :key="option.text"
              type="button"
              class="suggested-reply-chip"
              :disabled="sending"
              @click="sendSuggestedReply(option.text, item.id, option.optionIndex)"
            >
              {{ option.text }}
            </button>
          </div>
        </div>
      </div>

      <button v-if="!followLatest" type="button" class="chat-return-latest" aria-label="回到最新回复" title="回到最新回复" @click="returnToLatest"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 4v16m-6-6 6 6 6-6" /></svg></button>
      </div>
      <TeachBackPanel
        :picker-open="teachBackPickerOpen"
        :active="teachBackActive"
        :available="Boolean(teachBack?.available)"
        :mode="teachBackMode"
        :target="teachBack?.target ?? null"
        :target-options="teachBackTargetOptions"
        :starting="teachBackStarting"
        :sending="teachBackSending"
        :turn-count="teachBackActiveEpisodeTurnCount"
        :question-excerpt="teachBackQuestionExcerpt"
        :anchor-excerpt="teachBackAnchorExcerpt"
        :image-attachment="teachBackTaskImageAttachment"
        :image-src="messageAttachmentSrc(teachBackTaskImageAttachment)"
        :has-unsent-image="Boolean(pendingImageFile)"
        :stopping-exit-state="teachBackStoppingExitState"
        :exit-storage-restricted="teachBackExitStorageRestricted"
        :exit-settling="teachBackExitSettling"
        :exit-can-send="teachBackExitCanSendOrdinary"
        :exit-disabled="teachBackExit?.reason === 'disabled'"
        :can-retry-exit="canControlTeachBackExit && !teachBackExitCanSendOrdinary"
        :carry-over="teachBackCarryOver"
        :can-undo-carry-over="teachBackCarryOverUndoDraft !== null"
        @select-target="startTeachBackWithTarget"
        @cancel-picker="cancelTeachBackPicker"
        @change-target="changeTeachBackTarget"
        @exit="exitTeachBack"
        @open-image="openMessageAttachment"
        @refresh-status="refreshUnconfirmedTeachBackStop"
        @retry-exit="settleTeachBackExit('retry')"
        @apply-carry-over="applyTeachBackCarryOver"
        @dismiss-carry-over="dismissTeachBackCarryOver"
        @undo-carry-over="undoTeachBackCarryOver"
      />
      <div class="chat-controls">
        <template v-if="teachBackActive">
          <el-input
            ref="teachBackInputRef"
            v-model="teachBackInput"
            class="chat-message-input teach-back-message-input"
            :disabled="teachBackSending || teachBackStopping || !teachBack?.available"
            type="textarea"
            :rows="3"
            maxlength="6000"
            resize="none"
            :placeholder="teachBack?.available ? '用自己的话讲这一步就行' : '当前反向讲解已关闭，请点返回普通答疑'"
            aria-label="讲给 AI 听的这一步说明"
            @focus="handleMessageInputFocus"
            @compositionstart="teachBackComposerComposing = true"
            @compositionend="teachBackComposerComposing = false"
            @change="teachBackComposerComposing = false"
          />
          <FormulaEditor
            :key="teachBackDraftKey || 'teach-back-formula'"
            v-model="teachBackInput"
            :disabled="teachBackSending || teachBackStopping || !teachBack?.available"
            :composer-composing="teachBackComposerComposing"
            :get-composer-selection="getTeachBackComposerSelection"
            @finished="restoreTeachBackComposerSelection"
          />
          <div v-if="teachBackLocalPrompt === 'help'" class="teach-back-banner teach-back-banner--inline" role="status">
            <span>卡住了可以直接返回普通答疑，不会扣答疑次数。</span>
            <div class="teach-back-banner__actions">
              <button type="button" class="primary-button teach-back-action-btn" @click="exitTeachBack('stuck')">返回普通答疑</button>
              <button type="button" class="ghost-button teach-back-action-btn" @click="teachBackLocalPrompt = null">继续写</button>
            </div>
          </div>
          <div v-else-if="teachBackLocalPrompt === 'new_topic'" class="teach-back-banner teach-back-banner--inline" role="status">
            <span>这段还在讲原来的题。要换题或发新图，请回普通答疑。</span>
            <div class="teach-back-banner__actions">
              <button type="button" class="primary-button teach-back-action-btn" @click="exitTeachBack('manual', { preserveDraftToOrdinary: true })">带着草稿返回</button>
              <button type="button" class="ghost-button teach-back-action-btn" @click="teachBackLocalPrompt = null">留在这里</button>
            </div>
          </div>
          <div v-if="teachBackDefaultModelChanged" class="teach-back-banner teach-back-banner--stopping teach-back-banner--inline" role="status">
            <span>默认模型已变更为 {{ defaultModel?.name || '新模型' }}，请确认后再发。</span>
            <button type="button" class="ghost-button teach-back-action-btn" @click="confirmTeachBackDefaultModelChange">确认使用当前默认模型</button>
          </div>
          <p v-if="teachBackSending" class="stream-hint" role="status">{{ teachBackStopping ? '正在停止本轮回复…' : '我在听，核对完成后会给出简短回应。' }}</p>
          <p v-else-if="teachBackErrorNotice" class="chat-error" role="alert">{{ teachBackErrorNotice }}</p>
          <button
            v-if="teachBack?.pending && !teachBackSending && !teachBackStopping && currentConversationId"
            type="button"
            class="ghost-button teach-back-action-btn"
            @click="refreshTeachBackSummary(currentConversationId)"
          >查看最新讲解状态</button>
          <p v-if="!teachBackSending && !teachBackErrorNotice && !teachBackModelCheck.allowed" class="teach-back-composer-note" role="status">{{ teachBackModelCheck.reason }}</p>
          <p v-if="teachBackStorageRestricted" class="teach-back-composer-note">这份未发草稿只保留在当前页面。</p>
          <div class="chat-composer-footer chat-composer-footer--teach-back">
            <button
              ref="modelPickerTrigger"
              type="button"
              class="ghost-button chat-model-trigger"
              :class="{ 'chat-model-trigger--problem': Boolean(selectedModelProblem || !teachBackModelCheck.allowed) }"
              aria-haspopup="dialog"
              :aria-expanded="modelPickerOpen"
              :disabled="teachBackSending"
              :title="selectedModel ? `${selectedModel.name} · ${selectedModelQuota}${selectedModelProblem ? ` · ${selectedModelProblem}` : ''}` : undefined"
              @click="openModelPicker"
            >
              <strong>
                <span class="sr-only">答疑模型 · </span>
                <span class="chat-model-name">{{ selectedModel?.name || '默认答疑' }}<span v-if="!chosenModel && selectedModel" class="chat-model-default-tag">（默认）</span></span>
                <span class="chat-model-caret" aria-hidden="true">⌄</span>
              </strong>
              <small>{{ selectedModelQuota }}<template v-if="selectedModelProblem"> · {{ selectedModelProblem }}</template></small>
            </button>
            <label class="deep-reasoning-control">
              <input v-model="form.deepReasoning" type="checkbox" :disabled="teachBackSending || !canUseDeepReasoning || !teachBack?.available" />
              <span>
                深度推理
                <small v-if="selectedModel?.reasoning_defaults_to_low" class="reasoning-default">未勾选用低档</small>
              </span>
              <span v-if="!selectedModel?.reasoning_defaults_to_low" class="composer-helper">{{ canUseDeepReasoning ? '复杂题可开启，等待更久' : '当前模型不支持' }}</span>
            </label>
            <div class="chat-primary-actions">
              <button
                type="button"
                class="ghost-button teach-back-action-btn"
                @click="exitTeachBack('stuck')"
              >
                我也卡住了
              </button>
              <button
                v-if="teachBackSending"
                type="button"
                class="ghost-button teach-back-action-btn"
                :disabled="teachBackStopping"
                @click="stopTeachBackTurn"
              >
                停止本轮
              </button>
              <button
                v-else-if="canRetryTeachBack"
                type="button"
                class="primary-button send-question-button"
                :disabled="teachBackRetryChecking"
                @click="retryTeachBackTurn"
              >
                {{ teachBackRetryChecking ? '检查中…' : '重试本次讲解' }}
              </button>
              <button
                v-else
                type="button"
                class="primary-button send-question-button"
                :disabled="!canSendTeachBack"
                @click="sendTeachBackMessage"
              >
                讲给 AI 听
              </button>
            </div>
          </div>
        </template>
        <template v-else>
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
        <el-input
          ref="messageInputRef"
          v-model="form.message"
          class="chat-message-input"
          :disabled="sending || composerEditingLocked"
          type="textarea"
          :rows="3"
          maxlength="6000"
          resize="none"
          :placeholder="composerLockMessage || '把题目发给我，也可以先说说你试过什么、卡在哪里'"
          aria-label="输入你的问题或当前思路"
          @focus="handleMessageInputFocus"
          @compositionstart="composerComposing = true"
          @compositionend="composerComposing = false"
          @change="composerComposing = false"
        />
        <FormulaEditor
          :key="buildDraftStorageKey()"
          v-model="form.message"
          :disabled="sending || composerEditingLocked"
          :composer-composing="composerComposing"
          :get-composer-selection="getComposerSelection"
          @finished="restoreComposerSelection"
        />
        <p v-if="sending" class="stream-hint">{{ stopping ? '正在停止生成…' : '正在陪你梳理思路，可随时停止。' }}</p>
        <p v-else-if="draftImageStatus === 'loading'" class="stream-hint" role="status">正在恢复草稿题图…</p>
        <div v-else-if="draftImageStatus === 'missing'" class="stream-hint" role="status">
          原题图未能恢复，请重新选图。
          <button type="button" class="ghost-button" :disabled="composerLocked" @click="fileInputRef?.click()">重新选图</button>
          <button type="button" class="ghost-button" :disabled="composerLocked" @click="removePendingImage">移除原题图</button>
        </div>
        <p v-else-if="composerLockMessage" class="stream-hint" role="status">{{ composerLockMessage }}</p>
        <div v-if="showRoleTeachBackHint" class="chat-role-teachback-hint" role="status">
          <span>本题前文已使用答疑搭档；如需体验「换我来讲」，请用标准导师开启一道新题</span>
          <button
            type="button"
            class="ghost-button chat-role-teachback-hint__btn"
            @click="startNewQuestionWithStandardTutor"
          >
            用标准导师开新题
          </button>
        </div>
        <div class="chat-composer-footer" :class="{ 'chat-composer-footer--with-role': showRoleTrigger }">
          <div class="chat-secondary-actions">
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
            <el-dropdown :disabled="sending || composerLocked" trigger="click" placement="top-start">
              <button type="button" class="ghost-button attachment-trigger" :disabled="sending || composerLocked">
                {{ pendingImageFile ? '更换题图' : '添加题图' }}
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item @click="triggerCameraCapture">拍照上传</el-dropdown-item>
                  <el-dropdown-item @click="fileInputRef?.click()">从文件选择</el-dropdown-item>
                  <el-dropdown-item @click="triggerGalleryPicker">从相册选择</el-dropdown-item>
                  <el-dropdown-item v-if="pendingImageFile" divided @click="pendingImageFile && openCropDialog(pendingImageFile)">裁剪当前题图</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <button
              v-if="latestQuestionImage && !pendingImagePreviewUrl && !draftImageStatus"
              type="button"
              class="ghost-button attachment-trigger"
              aria-label="回看本对话最近的题图"
              @click="openMessageAttachment(latestQuestionImage)"
            >回看题图</button>
            <span class="composer-helper">先检查题图完整，再发送（一次 1 张）</span>
          </div>
          <div v-if="showRoleTrigger" class="chat-role-trigger-group">
            <button
              ref="rolePickerTrigger"
              type="button"
              class="ghost-button chat-role-trigger"
              :class="{ 'chat-role-trigger--active': Boolean(selectedAgentRole) }"
              aria-haspopup="dialog"
              :aria-expanded="rolePickerOpen"
              :aria-label="roleTriggerAriaLabel"
              :disabled="sending || composerLocked"
              :title="selectedAgentRole ? `${selectedAgentRole.display_name}（点击切换答疑搭档）` : '答疑搭档（当前：标准导师）'"
              @click="openRolePicker"
            >
              <span class="chat-role-trigger__full">
                {{ selectedAgentRole ? `${selectedAgentRole.emoji || '💬'} ${selectedAgentRole.display_name}` : '💬 标准导师' }}
              </span>
              <span class="chat-role-trigger__short" aria-hidden="true">
                {{ selectedAgentRole ? `${selectedAgentRole.emoji || '💬'} ${selectedAgentRole.display_name}` : '💬 搭档' }}
              </span>
              <span class="chat-model-caret" aria-hidden="true">⌄</span>
            </button>
            <button
              v-if="selectedAgentRole"
              type="button"
              class="ghost-button chat-role-clear"
              aria-label="切回标准导师"
              title="切回标准导师"
              :disabled="sending || composerLocked"
              @click="chooseAgentRole(null)"
            >
              ×
            </button>
          </div>
          <button
            ref="modelPickerTrigger"
            type="button"
            class="ghost-button chat-model-trigger"
            :class="{ 'chat-model-trigger--problem': Boolean(selectedModelProblem) }"
            aria-haspopup="dialog"
            :aria-expanded="modelPickerOpen"
            :disabled="sending"
            :title="selectedModel ? `${selectedModel.name} · ${selectedModelQuota}${selectedModelProblem ? ` · ${selectedModelProblem}` : ''}` : undefined"
            @click="openModelPicker"
          >
            <strong>
              <span class="sr-only">答疑模型 · </span>
              <span class="chat-model-name">{{ selectedModel?.name || '默认答疑' }}<span v-if="!chosenModel && selectedModel" class="chat-model-default-tag">（默认）</span></span>
              <span class="chat-model-caret" aria-hidden="true">⌄</span>
            </strong>
            <small>{{ selectedModelQuota }}<template v-if="selectedModelProblem"> · {{ selectedModelProblem }}</template></small>
          </button>
          <label class="deep-reasoning-control">
            <input v-model="form.deepReasoning" type="checkbox" :disabled="sending || composerLocked || !canUseDeepReasoning" />
            <span>
              深度推理
              <small v-if="selectedModel?.reasoning_defaults_to_low" class="reasoning-default">未勾选用低档</small>
            </span>
            <span v-if="!selectedModel?.reasoning_defaults_to_low" class="composer-helper">{{ canUseDeepReasoning ? '复杂题可开启，等待更久' : '当前模型不支持' }}</span>
          </label>
          <div class="chat-primary-actions">
            <button v-if="sending" type="button" class="ghost-button" :disabled="stopping" @click="stopStreaming">停止生成</button>
            <button v-else-if="canRetryQuestion" type="button" class="primary-button send-question-button" @click="retryFailedQuestion()">
              重试本次答疑
            </button>
            <button
              v-else
              type="button"
              class="primary-button send-question-button"
              :disabled="!canSend || matchesSubmittedDraft"
              :aria-describedby="teachBackExit ? 'teach-back-exit-status' : undefined"
              :title="matchesSubmittedDraft ? '请先查看学习记录，或修改草稿后发送新问题。' : undefined"
              @click="sendMessage"
            >
              {{ matchesSubmittedDraft ? '原稿已提交' : '发送问题' }}
            </button>
          </div>
        </div>
        </template>
        <p class="sr-only" role="status" aria-atomic="true">
          {{ selectedModel?.name }}，{{ selectedModelQuota }}{{ selectedModelProblem ? `，${selectedModelProblem}` : '' }}
        </p>
        <p class="sr-only" aria-live="polite" aria-atomic="true">{{ screenReaderAnnouncement }}</p>
      </div>
      <footer class="study-bottom-meta" aria-label="系统信息与仓库共创入口">
        <span class="study-bottom-meta__info">
          {{ selectedSubject ? `${selectedSubject.name} · ${subjectCapabilityLabel(selectedSubject)}` : 'StudyAgent' }} · 仅作思路引导
        </span>
        <GitHubRepoText tone="light" />
      </footer>

      <el-dialog
        v-model="rolePickerOpen"
        title="选择答疑搭档"
        class="chat-role-picker-dialog"
        width="min(540px, calc(100vw - 32px))"
        top="5vh"
        append-to-body
        @closed="rolePickerTrigger?.focus()"
      >
        <p class="chat-role-picker-notice" role="note">
          试行版 · 搭档仅调整说话语气与鼓励方式（AI 风格模拟 · 非本人回复），不会直接给答案。用搭档开启的题目暂不支持「换我来讲」，想自己讲题请用标准导师开新题。
        </p>
        <div class="chat-role-options">
          <button
            type="button"
            class="chat-role-card"
            :aria-current="form.roleId === null ? 'true' : undefined"
            @click="chooseAgentRole(null)"
          >
            <div class="chat-role-card__head">
              <strong>🤖 标准导师（默认）</strong>
            </div>
            <p class="chat-role-card__desc">保持原有苏格拉底引导风格，支持「换我来讲」等全部功能。</p>
          </button>
          <button
            v-for="role in agentRoles"
            :key="role.id"
            type="button"
            class="chat-role-card"
            :aria-current="form.roleId === role.id ? 'true' : undefined"
            @click="chooseAgentRole(role.id)"
          >
            <div class="chat-role-card__head">
              <strong>{{ role.emoji ? `${role.emoji} ` : '' }}{{ role.display_name }}</strong>
              <span v-if="role.tags?.length" class="chat-role-card__tags">
                <span v-for="tag in role.tags.slice(0, 2)" :key="tag" class="chat-role-tag">{{ tag }}</span>
              </span>
            </div>
            <span v-if="role.disclosure" class="chat-role-card__disclosure">{{ role.disclosure }}</span>
            <p class="chat-role-card__desc">{{ role.description }}</p>
            <p v-if="role.sample_utterance" class="chat-role-card__sample">试听：“{{ role.sample_utterance }}”</p>
          </button>
        </div>
        <template #footer>
          <button
            type="button"
            class="ghost-button"
            :aria-current="form.roleId === null ? 'true' : undefined"
            @click="chooseAgentRole(null)"
          >
            一键切回标准导师<template v-if="form.roleId === null">（当前）</template>
          </button>
        </template>
      </el-dialog>

      <el-dialog
        v-model="modelPickerOpen"
        title="选择答疑模型"
        width="min(460px, calc(100vw - 32px))"
        append-to-body
        @closed="modelPickerTrigger?.focus()"
      >
        <div class="chat-model-options">
          <button
            v-for="model in chatModels"
            :key="model.key"
            type="button"
            :aria-current="chosenModel?.key === model.key ? 'true' : undefined"
            :disabled="!!modelProblem(model, true)"
            @click="chooseChatModel(model)"
          >
            <strong>{{ model.name }}<template v-if="model.key === defaultModel?.key">（默认）</template></strong>
            <small>
              {{ modelQuotaLabel(model) }}<template v-if="modelProblem(model, true)"> · {{ modelProblem(model, true) }}</template>
              <template v-if="teachBackActive && teachBack?.allowed_model_keys?.length && !teachBack.allowed_model_keys.includes(model.key)"> · 暂未开放反向讲解</template>
              <template v-if="model.supports_deep_reasoning"> · 支持深度推理</template>
            </small>
          </button>
        </div>
        <template #footer>
          <button type="button" class="ghost-button" :aria-current="!chosenModel ? 'true' : undefined"
            @click="chooseChatModel(null)">默认模型自动选择<template v-if="!chosenModel">（当前）</template></button>
        </template>
      </el-dialog>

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
            <el-input
              v-if="recommendationMode === 'keyword'"
              v-model="recommendationKeyword"
              :disabled="recommendationLoading"
              maxlength="500"
              placeholder="输入知识点、题型或章节关键词，例如：牛顿第二定律 受力分析"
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

    <el-drawer
      v-model="historyOpen"
      direction="ltr"
      size="360px"
      :with-header="false"
      class="study-history-drawer"
      aria-label="对话历史"
    >
      <div class="history-drawer-content">
        <header class="history-drawer-header">
          <div>
            <h2>学习记录</h2>
            <p>需要时再回来查看，不打断眼前的思考。</p>
          </div>
          <button type="button" class="study-tool-button" aria-label="关闭对话历史" @click="historyOpen = false">关闭</button>
        </header>
        <div class="history-drawer-actions">
          <button
            type="button"
            class="primary-button"
            :disabled="sending || activeConversationLimitReached"
            :title="activeConversationLimitReached ? '请先归档或删除一个旧对话，再新建' : '新建对话'"
            @click="startNewConversation()"
          >新建对话</button>
          <button type="button" class="ghost-button" @click="loadConversations">刷新</button>
        </div>
        <p class="composer-helper">
          未归档对话 {{ activeConversationCount }} / {{ MAX_ACTIVE_CONVERSATIONS }}；归档后仍可查看。
          <template v-if="activeConversationLimitReached">已达上限，请先归档或删除一个旧对话，再新建或恢复。</template>
        </p>
        <div class="history-drawer-actions" role="group" aria-label="筛选学习记录">
          <button type="button" class="ghost-button" :class="{ 'history-filter-active': !showArchived }" :aria-pressed="!showArchived" @click="showArchived = false">历史对话</button>
          <button type="button" class="ghost-button" :class="{ 'history-filter-active': showArchived }" :aria-pressed="showArchived" @click="showArchived = true">已归档</button>
        </div>
        <RouterLink :to="`${accountPath}/growth`" class="incentive-summary-card" @click="historyOpen = false">
          <div><span>成长积分</span><strong>{{ incentiveSummary.total_points }}</strong></div>
          <div><span>等级</span><strong>L{{ incentiveSummary.level }}</strong></div>
          <div><span>连续学习</span><strong>{{ incentiveSummary.current_streak_days }} 天</strong></div>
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
              <button type="button" class="ghost-button" :disabled="sending || archivingConversationIds.has(item.id) || deletingConversationIds.has(item.id)" :aria-label="`${item.is_archived ? '恢复对话' : '归档对话'}：${conversationTopic(item)}`" @click="toggleConversationArchive(item)">
                {{ archivingConversationIds.has(item.id) ? '保存中...' : (item.is_archived ? '恢复' : '归档') }}
              </button>
              <button type="button" class="ghost-button" :disabled="pinningConversationIds.has(item.id)" :aria-pressed="item.is_pinned" @click="toggleConversationPin(item)">
                {{ item.is_pinned ? '取消置顶' : '置顶' }}
              </button>
              <button
                type="button"
                class="ghost-button ghost-button--danger"
                :disabled="sending || deletingConversationIds.has(item.id)"
                :aria-label="`${deletingConversationIds.has(item.id) ? '正在删除' : '删除对话'}：${conversationTopic(item)}`"
                @click="deleteConversation(item)"
              >
                {{ deletingConversationIds.has(item.id) ? '删除中...' : '删除' }}
              </button>
            </div>
          </article>
        </div>
      </div>
    </el-drawer>

    <el-dialog
      v-model="editQuestionOpen"
      title="编辑问题"
      width="min(92vw, 560px)"
      @opened="editQuestionInput?.focus()"
    >
      <el-input
        ref="editQuestionInput"
        v-model="editedQuestionText"
        type="textarea"
        :rows="4"
        maxlength="6000"
        aria-label="修改问题内容"
      />
      <p v-if="stoppedQuestion?.bubble.attachment" class="composer-helper">重新发送时会保留原题图。</p>
      <template #footer>
        <button type="button" class="ghost-button" @click="editQuestionOpen = false">取消</button>
        <button type="button" class="primary-button" :disabled="!canResendEditedQuestion" @click="resendEditedQuestion">重新发送</button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="resolveDialogVisible"
      class="resolve-dialog"
      title="完成本次思考"
      width="min(92vw, 540px)"
      destroy-on-close
      :close-on-click-modal="false"
      :close-on-press-escape="!resolveSubmitting"
      :show-close="!resolveSubmitting"
      @closed="resetResolveDialog"
    >
      <div class="resolve-dialog__content">
        <p>完成后，这段对话会标记为已解决，仍可在学习记录中查看。想继续追问时，从「更多」选择「恢复继续思考」。</p>
        <label for="resolve-reflection">关键思路（可选）</label>
        <el-input
          id="resolve-reflection"
          v-model="resolveReflection"
          type="textarea"
          :rows="5"
          maxlength="500"
          show-word-limit
          resize="none"
          :disabled="resolveSubmitting"
          placeholder="例如：我先确定受力方向，再利用平衡条件判断……"
          aria-label="本次思考的关键思路"
        />
        <p
          class="resolve-dialog__hint"
          :class="{ 'resolve-dialog__hint--warning': resolveReflectionLength > 0 && !canSubmitReflection }"
          aria-live="polite"
        >
          {{ resolveReflectionHint }}
        </p>
      </div>
      <template #footer>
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
      </template>
    </el-dialog>

    <el-dialog
      v-model="cropDialogVisible"
      class="image-crop-dialog"
      title="框选有效题目范围"
      width="min(94vw, 860px)"
      align-center
      append-to-body
      :close-on-click-modal="false"
      :close-on-press-escape="!cropApplying"
      :show-close="!cropApplying"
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
      <template #footer>
        <div class="image-crop-dialog__footer">
          <button type="button" class="ghost-button" :disabled="cropApplying || cropRotating" @click="cancelCropDialog">取消</button>
          <button type="button" class="ghost-button" :disabled="cropApplying || cropRotating || !cropSourceFile" @click="useOriginalCropSource">使用原图</button>
          <button type="button" class="primary-button" :disabled="cropApplying || cropRotating || !cropImageReady" @click="applyImageCrop">
            {{ cropApplying ? '裁剪中...' : '确认裁剪' }}
          </button>
        </div>
      </template>
    </el-dialog>

    <el-dialog
      v-model="activeReplyDialog"
      title="上一条回答仍在生成"
      width="min(620px, 94vw)"
      :close-on-click-modal="false"
      :close-on-press-escape="!activeReply.stopping"
      :show-close="!activeReply.stopping"
      @close="closeActiveReplyPreview"
    >
      <p>这次的问题已保留为草稿。</p>
      <p v-if="activeReply.error" role="alert">{{ activeReply.error }}</p>
      <div
        v-if="activeReply.content"
        class="message-body active-reply-preview"
        v-html="renderMessageBody(activeReply.content, activeReply.assets)"
      ></div>
      <p v-else-if="activeReply.viewing && !activeReply.error" role="status">正在续接上一条回答…</p>
      <template #footer>
        <div class="row-actions">
          <button type="button" class="ghost-button" :disabled="activeReply.stopping" @click="activeReplyDialog = false">返回草稿</button>
          <button v-if="!activeReply.finished" type="button" class="ghost-button" :disabled="activeReply.stopping || (activeReply.viewing && !activeReply.error)" @click="viewActiveReply">继续查看</button>
          <button type="button" class="primary-button" :disabled="activeReply.stopping" @click="stopActiveReplyAndSend">
            {{ activeReply.stopping ? '正在停止…' : activeReply.finished ? '发送草稿' : '停止后发送' }}
          </button>
        </div>
      </template>
    </el-dialog>

    <el-dialog
      v-model="chatBanDialogVisible"
      title="问答权限已封禁"
      width="min(460px, 92vw)"
      :close-on-click-modal="false"
      append-to-body
    >
      <p style="white-space: pre-line; line-height: 1.8; overflow-wrap: anywhere">{{ chatBanDialogMessage }}</p>
      <template #footer>
        <button type="button" class="ghost-button" @click="openChatBanAppeal">意见反馈/申诉</button>
        <button type="button" class="primary-button" @click="chatBanDialogVisible = false">我知道了</button>
      </template>
    </el-dialog>

    <el-dialog v-model="imagePreviewVisible" class="chat-image-dialog" title="查看完整题图" width="min(96vw, 1000px)" @closed="previewAttachment = null">
      <div class="row-actions">
        <button class="ghost-button" @click="imagePreviewZoom = Math.min(4, imagePreviewZoom + 0.5)">放大</button>
        <button class="ghost-button" @click="imagePreviewZoom = Math.max(1, imagePreviewZoom - 0.5)">缩小</button>
      </div>
      <div class="chat-image-preview">
        <img v-if="imagePreviewUrl && !imagePreviewError" :src="imagePreviewUrl" :alt="previewAttachment?.filename || '题图'" :style="{ width: imagePreviewZoom === 1 ? 'auto' : `${imagePreviewZoom * 100}%`, maxWidth: imagePreviewZoom === 1 ? '100%' : 'none', maxHeight: imagePreviewZoom === 1 ? '50vh' : 'none', marginInline: 'auto' }" @error="handlePreviewImageError" />
        <p v-else>{{ imagePreviewError || '图片加载中...' }}</p>
      </div>
      <button v-if="imagePreviewError" class="ghost-button" @click="openMessageAttachment(previewAttachment)">重试加载</button>
      <template #footer><button type="button" class="primary-button" @click="imagePreviewVisible = false">关闭题图</button></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.campus-material {margin:0 auto 18px;max-width:54rem;width:100%;padding:16px 20px;box-sizing:border-box;border-left:4px solid #19766f;background:#eef8f7;color:#12383b;border-radius:10px;overflow-wrap:anywhere;line-height:1.75}
.campus-material h2 {font-size:1.1rem;margin:0 0 8px}
.campus-material img {max-width:100%;max-height:44vh;object-fit:contain}
.campus-return {min-width:44px;min-height:44px}
.message-body--located {border-radius:10px;outline:2px solid var(--brand);outline-offset:6px;background:rgba(15,118,110,0.08)}
.bubble.user .message-body--located {outline:2px solid #f7c97e;background:rgba(255,255,255,0.16)}
</style>
